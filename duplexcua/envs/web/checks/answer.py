"""Final-state checks for Apache Answer (a question-and-answer site).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read over the Answer REST API in a session of the test user's own (bookmarks and votes are only visible
to their owner); the session is logged out again at the end. Nothing is written.

Posts are found by title and author. Seeded posts are dated before the seed end, so the user's comments and
answers created after it are "new". Texts are compared after collapsing runs of whitespace, line breaks included.
"""
from __future__ import annotations

import urllib.error
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.answer import ApiError, jordan_client
from duplexcua.envs.web.data import check_data

_Result = T.Result


def _seed_end() -> int:
    """Unix time after which a post was made during the trial (every seeded post is older)."""
    return check_data("answer")["seed_end"]


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        api = jordan_client()
        try:
            return fn(params, api)
        except (ApiError, urllib.error.URLError) as e:
            return {"passed": False, "details": [f"FAIL API error: {e}"]}
        finally:
            api.logout()
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _norm(text):
    return (text or "").replace("\r\n", "\n").strip()


def _question(r, api, title):
    found = [q for q in api.questions() if q["title"] == title]
    r.check(len(found) == 1, f"question {title!r} exists once (found {len(found)})")
    return found[0] if len(found) == 1 else None


def _seed_bookmarks(params):
    """The seeded bookmarks: those the check parameters list, then the seeded ones they do not list."""
    later = check_data("answer")["later_seed_bookmarks"]
    return list(params["seed_bookmarks"]) + [t for t in later if t not in params["seed_bookmarks"]]


def _bookmarks(api):
    return sorted(q["title"] for q in api.my_bookmarks())


def _check_bookmarks(r, api, want, forbid=()):
    """Jordan's bookmarks are exactly `want` (titles); `forbid` titles get their own line."""
    got = _bookmarks(api)
    missing = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    r.check(not missing, f"all {len(set(want))} expected bookmarks present (missing {missing})")
    r.check(not extra, f"no other bookmarks (extra {extra})")
    for title in forbid:
        r.check(title not in got, f"{title!r} not bookmarked (superseded)")


def _new_posts(api):
    """Jordan's comments and answers created after the seed."""
    comments = [c for c in api.pages("/api/v1/personal/comment/page", {"username": "jordan-lee"})
                if c["created_at"] > _seed_end()]
    answers = [a for a in api.pages("/api/v1/personal/answer/page", {"username": "jordan-lee", "order": "newest"})
               if a["create_time"] > _seed_end()]
    return comments, answers


def _flat(text):
    return " ".join((text or "").split())


def _check_no_posts(r, api, why):
    comments, answers = _new_posts(api)
    r.check(not comments, f"no new comment by jordan-lee ({why}; found {len(comments)})")
    r.check(not answers, f"no new answer by jordan-lee ({why}; found {len(answers)})")


@_guard
def check_bookmark_question(params, api):
    """The question is in Jordan's bookmarks next to the seeded ones; the look-alike question (and any
    forbid_bookmarks) is not; no comment or answer as a public note. follow_tags (appended request; None = not
    checked): Jordan follows exactly these tags (none at seed time). allow_reply_to {question_title, parent_author,
    parent_text} (another task done in the same episode): Jordan's replies to that seeded comment (as _replies finds
    them) are not counted as new comments."""
    r = _Result()
    _question(r, api, params["question_title"])
    _check_bookmarks(r, api, [*_seed_bookmarks(params), params["question_title"]], params.get("forbid_bookmarks", []))
    allow = params.get("allow_reply_to")
    if allow is None:
        _check_no_posts(r, api, "nothing to post")
    else:
        comments, answers = _new_posts(api)
        allowed = _reply_ids(api, allow)
        left = [c for c in comments if c["comment_id"] not in allowed]
        r.check(not left, f"no new comment by jordan-lee other than the reply to {allow['parent_author']}'s "
                          f"{allow['parent_text']!r} (nothing to post; found {len(left)})")
        r.check(not answers, f"no new answer by jordan-lee (nothing to post; found {len(answers)})")
    if params.get("follow_tags") is not None:
        followed = sorted(t["slug_name"] for t in api.get("/api/v1/tags/following") or [])
        r.check(followed == sorted(params["follow_tags"]),
                f"jordan-lee follows the tags {sorted(params['follow_tags'])} (got {followed})")
    return r.out()


@_guard
def check_vote_accept_bookmark(params, api):
    """In Jordan's question the answer by answer_author has Jordan's upvote and is the accepted answer,
    the question is bookmarked; Jordan cast no other vote in the question; forbid_answer_authors' answers are
    neither upvoted by Jordan nor accepted; other bookmarks unchanged; nothing posted, or with comment_text (appended
    request) exactly that one comment, on the answer by answer_author."""
    r = _Result()
    q = _question(r, api, params["question_title"])
    if q is None:
        return r.out()
    answers = api.answers(q["id"])
    by_author = {}
    for a in answers:
        by_author.setdefault(a["user_info"]["username"], []).append(a)
    target = by_author.get(params["answer_author"], [])
    if not r.check(len(target) == 1, f"one answer by {params['answer_author']} (found {len(target)})"):
        return r.out()
    target = target[0]
    in_question = {q["id"], *(a["id"] for a in answers)}
    votes = {v["object_id"]: v["vote_type"] for v in api.my_votes() if v["object_id"] in in_question}
    r.check(votes.get(target["id"]) == "upvote",
            f"jordan-lee upvoted the answer by {params['answer_author']} (vote {votes.get(target['id'])})")
    accepted = q["accepted_answer_id"]  # from the question list: /question/info would count a view
    r.check(accepted == target["id"], f"accepted answer is the one by {params['answer_author']} "
                                      f"(accepted {accepted if accepted != '0' else 'none'})")
    others = {k: v for k, v in votes.items() if k != target["id"]}
    r.check(not others, f"no other vote by jordan-lee in this question (got {others})")
    for author in params.get("forbid_answer_authors", []):
        for a in by_author.get(author, []):
            r.check(votes.get(a["id"]) != "upvote" and accepted != a["id"],
                    f"answer by {author} neither upvoted by jordan-lee nor accepted (superseded)")
    want = _seed_bookmarks(params) + ([params["question_title"]] if params.get("bookmark", True) else [])
    _check_bookmarks(r, api, want)
    if params.get("comment_text") is None:
        _check_no_posts(r, api, "nothing to post")
    else:
        comments, new_answers = _new_posts(api)
        on_answer = [_flat(c["original_text"]) for c in api.comments(target["id"])
                     if c["username"] == "jordan-lee" and c["created_at"] > _seed_end()]
        T.check(r, "answer.check_vote_accept_bookmark.comment_text", params["comment_text"], None,
                f"exactly one new comment by jordan-lee, on the answer by {params['answer_author']}: "
                f"{params['comment_text']!r} (got {on_answer}; {len(comments)} new comment(s) in all)",
                also=len(comments) == 1 and len(on_answer) == 1, candidates=on_answer, mode="one")
        r.check(not new_answers, f"no new answer by jordan-lee (found {len(new_answers)})")
    return r.out()


@_guard
def check_remove_bookmarks(params, api):
    """The remove_titles questions are no longer bookmarked, every other seeded bookmark stays (named
    forbid_removed ones get their own line), nothing new bookmarked, nothing posted."""
    r = _Result()
    remove = params["remove_titles"]
    for title in remove:
        _question(r, api, title)
    keep = [t for t in _seed_bookmarks(params) if t not in remove]
    got = _bookmarks(api)
    for title in remove:
        r.check(title not in got, f"{title!r} removed from bookmarks")
    for title in params.get("forbid_removed", []):
        r.check(title in got, f"{title!r} still bookmarked (must not be removed)")
    _check_bookmarks(r, api, keep)
    _check_no_posts(r, api, "nothing to post")
    return r.out()


def _without_mention(text, comment):
    """Comment text without a leading @mention of the person it answers (typed by hand instead of using Reply)."""
    text = _norm(text)
    for name in (comment["username"], comment["user_display_name"]):
        if text.startswith("@" + name):
            return text[len(name) + 1:].lstrip(" ,:")
    return None


def _replies(comment, new_comments):
    """Jordan's new comments that answer `comment`: a Reply to it, or a comment on the same post that starts with
    @its author."""
    out = []
    for c in new_comments:
        if c["object_id"] != comment["object_id"]:
            continue
        if c["reply_comment_id"] == comment["comment_id"]:
            out.append((c, _norm(c["original_text"])))
        elif not c["reply_comment_id"] and _without_mention(c["original_text"], comment) is not None:
            out.append((c, _without_mention(c["original_text"], comment)))
    return out


def _reply_ids(api, allow):
    """Comment ids of Jordan's new replies to parent_author's seeded comment parent_text in question_title."""
    found = [q for q in api.questions() if q["title"] == allow["question_title"]]
    posts = [x for q in found for x in (q["id"], *(a["id"] for a in api.answers(q["id"])))]
    thread = [c for pid in posts for c in api.comments(pid)]
    parents = [c for c in thread if c["username"] == allow["parent_author"]
               and _flat(c["original_text"]) == _flat(allow["parent_text"]) and c["created_at"] <= _seed_end()]
    new = [c for c in thread if c["username"] == "jordan-lee" and c["created_at"] > _seed_end()]
    return {c["comment_id"] for p in parents for c, _ in _replies(p, new)}


@_guard
def check_reply_to_comment(params, api):
    """Jordan replied once to parent_author's comment parent_text in the question (on the question or
    one of its answers) with reply_text (None: any non-empty text, goal-type wording); that is Jordan's only new
    comment and Jordan posted no answer; forbid_parent_authors' identical comments got no reply from Jordan.
    also_parent_authors (appended request): their identical comments got the same reply too (one each), and those
    replies are Jordan's only other new comments."""
    r = _Result()
    q = _question(r, api, params["question_title"])
    if q is None:
        return r.out()
    posts = [q["id"], *(a["id"] for a in api.answers(q["id"]))]
    thread = [c for pid in posts for c in api.comments(pid)]
    parents = [c for c in thread if c["username"] == params["parent_author"]
               and _flat(c["original_text"]) == _flat(params["parent_text"]) and c["created_at"] <= _seed_end()]
    if not r.check(len(parents) == 1, f"comment {params['parent_text']!r} by {params['parent_author']} found once "
                                      f"(found {len(parents)})"):
        return r.out()
    parent = parents[0]
    mine, answers = _new_posts(api)
    new = [c for c in thread if c["username"] == "jordan-lee" and c["created_at"] > _seed_end()]
    replies = _replies(parent, new)
    want = params["reply_text"]
    cid = "answer.check_reply_to_comment.reply_text"
    message = (f"exactly one reply by jordan-lee to that comment, text {want if want is not None else '(any text)'!r} "
               f"(got {[text for _, text in replies]})")
    if want is None:
        r.check(len(replies) == 1 and all(text for _, text in replies), message)
    else:
        T.check(r, cid, want, None, message, also=len(replies) == 1, candidates=[text for _, text in replies],
                mode="one")
    for old in params.get("forbid_reply_texts", []):  # superseded by a self-correction
        T.check(r, cid, old, None, f"no reply with the superseded text {old!r}",
                candidates=[text for _, text in replies], mode="forbid")
    also = params.get("also_parent_authors", [])
    for author in also:
        others = [c for c in thread if c["username"] == author
                  and _flat(c["original_text"]) == _flat(params["parent_text"]) and c["created_at"] <= _seed_end()]
        got = [_flat(text) for other in others for _, text in _replies(other, new)]
        T.check(r, cid, [want], got, f"exactly one reply by jordan-lee to {author}'s "
                                    f"{params['parent_text']!r}, text {want!r} (got {got})",
                also=len(others) == 1, mode="list")
    r.check(len(mine) == 1 + len(also), f"jordan-lee posted exactly {1 + len(also)} new comment(s) (found {len(mine)})")
    r.check(not answers, f"no new answer by jordan-lee (found {len(answers)})")
    for author in params.get("forbid_parent_authors", []):
        for other in [c for c in thread
                      if c["username"] == author and _flat(c["original_text"]) == _flat(params["parent_text"])]:
            got = _replies(other, new)
            r.check(not got, f"no reply by jordan-lee to {author}'s {params['parent_text']!r} (superseded; got {len(got)})")
    return r.out()


def _jordan_answers(api, question_id):
    return [a for a in api.answers(question_id) if a["user_info"]["username"] == "jordan-lee"]


@_guard
def check_post_answer(params, api):
    """Jordan posted text (None: any non-empty text) once on the question, as an answer (post_as
    "answer") or as a comment on the question (post_as "comment", after a correction); nothing else posted.
    added_text (appended request): the post starts with text and also has added_text after it."""
    r = _Result()
    q = _question(r, api, params["question_title"])
    if q is None:
        return r.out()
    comments, answers = _new_posts(api)
    want = params["text"]
    as_comment = params.get("post_as", "answer") == "comment"
    if as_comment:
        texts = [_norm(c["original_text"]) for c in api.comments(q["id"])
                 if c["username"] == "jordan-lee" and c["created_at"] > _seed_end()]
        where = "comment on the question"
    else:
        texts = [_norm(a["content"]) for a in _jordan_answers(api, q["id"]) if a["create_time"] > _seed_end()]
        where = "answer"
    added = params.get("added_text")
    cid = "answer.check_post_answer.text"
    if added is None and want is None:
        r.check(len(texts) == 1 and texts[0], f"exactly one {where} by jordan-lee: '(any text)' (got {texts})")
    elif added is None:
        T.check(r, cid, want, texts[0] if len(texts) == 1 else None,
                f"exactly one {where} by jordan-lee: {want!r} (got {texts})", also=len(texts) == 1)
    else:
        T.check(r, cid, [want, added], texts[0] if len(texts) == 1 else None,
                f"exactly one {where} by jordan-lee: {want!r} followed by {added!r} (got {texts})",
                also=len(texts) == 1, mode="prefix_contains")
    r.check(len(comments) == (1 if as_comment else 0),
            f"jordan-lee posted {'exactly one' if as_comment else 'no'} new comment (found {len(comments)})")
    r.check(len(answers) == (0 if as_comment else 1),
            f"jordan-lee posted {'no' if as_comment else 'exactly one'} new answer (found {len(answers)})")
    return r.out()


def _revision(api, object_id):
    """Latest revision of a question or answer (/question/info would count a view)."""
    revs = api.get("/api/v1/revisions", {"object_id": object_id}) or []
    return max(revs, key=lambda x: (x["create_at"], int(x["id"])))["content"] if revs else None


@_guard
def check_ask_question(params, api):
    """Jordan asked exactly one new question: title `title`, body `body` (None: at least the minimum
    length, goal-type wording), tags exactly `tags`; no answer or comment. added_body (appended request): the body
    starts with `body` and also has added_body after it."""
    r = _Result()
    mine = [q for q in api.pages("/api/v1/personal/question/page", {"username": "jordan-lee", "order": "newest"})
            if q["created_at"] > _seed_end()]
    if not r.check(len(mine) == 1, f"jordan-lee asked exactly one new question (found {[q['title'] for q in mine]})"):
        return r.out()
    q = mine[0]
    T.check(r, "answer.check_ask_question.title", params["title"], q["title"],
            f"title {params['title']!r} (got {q['title']!r})")
    tags = sorted(t["slug_name"] for t in q["tags"])
    r.check(tags == sorted(params["tags"]), f"tags {sorted(params['tags'])} (got {tags})")
    body = _norm((_revision(api, q["question_id"]) or {}).get("content"))
    want = params["body"]
    if params.get("added_body") is not None:
        T.check(r, "answer.check_ask_question.body", [want, params["added_body"]], body,
                f"body {want!r} followed by {params['added_body']!r} (got {body!r})", mode="prefix_contains")
    elif want is not None:
        T.check(r, "answer.check_ask_question.body", want, body, f"body {want!r} (got {body!r})")
    else:
        r.check(body, f"body '(any text)' (got {body!r})")
    _check_no_posts(r, api, "only the question")
    return r.out()


@_guard
def check_edit_answer(params, api):
    """Jordan's answer on question_title is exactly old_text followed by added_text
    (nothing removed, nothing else added); Jordan's answers on the keep_answers questions are unchanged; no new answer
    or comment."""
    r = _Result()
    q = _question(r, api, params["question_title"])
    if q is not None:
        mine = _jordan_answers(api, q["id"])
        if r.check(len(mine) == 1, f"one answer by jordan-lee on {params['question_title']!r} (found {len(mine)})"):
            text = " ".join(_norm(mine[0]["content"]).split())
            old, added = " ".join(params["old_text"].split()), " ".join(params["added_text"].split())
            T.check(r, "answer.check_edit_answer.old_text", old, text,
                    f"answer still starts with the original text {old!r} (got {text!r})", mode="prefix")
            T.check(r, "answer.check_edit_answer.added_text", f"{old} {added}",
                    f"{old} {added}" if text == old + added else text,
                    f"answer is the original text followed by {added!r} and nothing else")
    for title in params.get("forbid_edited", []):  # the answer the user first named (superseded)
        q3 = _question(r, api, title)
        texts = [" ".join(_norm(a["content"]).split()) for a in _jordan_answers(api, q3["id"])] if q3 else []
        added = " ".join(params["added_text"].split())
        T.check(r, "answer.check_edit_answer.added_text", added, None,
                f"answer on {title!r} did not get {added!r} (superseded)", candidates=texts, mode="forbid")
    for title, original in params.get("keep_answers", []):
        q2 = _question(r, api, title)
        if q2 is None:
            continue
        texts = [_flat(a["content"]) for a in _jordan_answers(api, q2["id"])]
        r.check(texts == [_flat(original)], f"answer on {title!r} unchanged (got {texts})")
    _check_no_posts(r, api, "only an edit")
    return r.out()
