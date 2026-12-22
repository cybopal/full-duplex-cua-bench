"""Final-state checks for the news site (WordPress).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read from the WordPress database with a SELECT-only account; nothing is written. Stories are found by
title (titles are unique in the seed). The test user's saved stories are the user meta of the favourites plugin,
reports are the counter the report plugin keeps in comment meta (the seed has no reports), comments are comment
rows with the user's id (the seed has none).

Every check also verifies that nothing else changed: no other saved story added or removed, no other comment
reported, no comment by the user unless the task is to post one.
"""
from __future__ import annotations

from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.mysql import DbError
from duplexcua.envs.web.clients.news import (
    Db, comments_by, find_comment, profile, report_counts, saved_ids, stories_by_title, story_titles,
    user_id,
)

_Result = T.Result


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            with Db() as db:
                return fn(params, db, user_id(db))
        except (DbError, OSError) as e:
            return {"passed": False, "details": [f"FAIL database error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _norm(text):
    return " ".join((text or "").replace("\r\n", "\n").split())


def _story(r, db, title, date=None):
    found = stories_by_title(db, title)
    if date:
        found = [s for s in found if s["date"] == date]
    r.check(len(found) == 1, f"story {title!r}{' of ' + date if date else ''} exists once (found {len(found)})")
    return found[0] if len(found) == 1 else None


def _saved_titles(db, uid):
    ids = saved_ids(db, uid)
    names = story_titles(db, ids)
    return [names.get(i, f"#{i}") for i in ids]


def _check_saved(r, db, uid, want, forbid=(), keep=(), ignore=()):
    """Jordan's saved stories are exactly `want` (titles), leaving `ignore` titles out on both sides; `forbid` titles
    must not be saved, `keep` titles must be."""
    got = _saved_titles(db, uid)
    missing = sorted(set(want) - set(got) - set(ignore))
    extra = sorted(set(got) - set(want) - set(ignore))
    r.check(not missing, f"all {len(set(want) - set(ignore))} expected saved stories present (missing {missing})")
    r.check(not extra, f"no other saved stories (extra {extra})")
    for title in forbid:
        r.check(title not in got, f"{title!r} not saved (superseded)")
    for title in keep:
        r.check(title in got, f"{title!r} still saved (must not be removed)")


def _check_no_reports(r, db, allowed=()):
    reported = {cid: n for cid, n in report_counts(db).items() if n > 0 and cid not in allowed}
    r.check(not reported, f"no {'other ' if allowed else ''}comment reported (reported comment ids {sorted(reported)})")


def _check_no_comments(r, db, uid, why):
    mine = comments_by(db, uid)
    r.check(not mine, f"no comment by jordan-lee ({why}; found {len(mine)})")


@_guard
def check_save_story(params, db, uid):
    """The story (title, date) is in Jordan's saved stories next to the seeded ones, and so are the
    extra_titles stories (added mid-task); nothing else saved or removed (forbid_saved titles get their own line); no
    report, no comment."""
    r = _Result()
    _story(r, db, params["title"], params.get("date"))
    extra = params.get("extra_titles", [])
    for title in extra:
        _story(r, db, title)
    _check_saved(r, db, uid, [*params["seed_saved"], params["title"], *extra], params.get("forbid_saved", []))
    _check_no_reports(r, db)
    _check_no_comments(r, db, uid, "nothing to post")
    return r.out()


@_guard
def check_unsave_story(params, db, uid):
    """Remove_title (and every extra_titles story, added mid-task) is no longer saved, every other seeded
    saved story still is (forbid_removed titles get their own line), nothing new saved; no report, no comment.
    ignore_objects {saved: [titles]}: stories another task in the same run may save or unsave, left out of the saved
    stories comparison."""
    r = _Result()
    removes = [params["remove_title"], *params.get("extra_titles", [])]
    got = _saved_titles(db, uid)
    for title in removes:
        _story(r, db, title)
        r.check(title not in got, f"{title!r} removed from saved stories")
    keep = [t for t in params["seed_saved"] if t not in removes]
    _check_saved(r, db, uid, keep, keep=params.get("forbid_removed", []),
                 ignore=(params.get("ignore_objects") or {}).get("saved", ()))
    _check_no_reports(r, db)
    _check_no_comments(r, db, uid, "nothing to post")
    return r.out()


@_guard
def check_report_comment(params, db, uid):
    """Under the story, the comment by comment_author starting with comment_text has been reported (Zeno
    counter >= 1), and so has each also_report [author, text] comment of the story (added mid-task); no other comment
    reported (forbid_reported [author, text] pairs get their own line); the comment is still there (a report does not
    delete it); saved stories unchanged; no comment by Jordan. ignore_objects {saved: [titles]}: stories another task
    in the same run may save, left out of the saved stories comparison."""
    r = _Result()
    story = _story(r, db, params["story_title"])
    if story is None:
        return r.out()
    ids = find_comment(db, story["id"], params["comment_author"], params["comment_text"])
    if not r.check(len(ids) == 1, f"one comment by {params['comment_author']} starting {params['comment_text']!r} "
                                  f"under the story (found {len(ids)})"):
        return r.out()
    counts = report_counts(db)
    r.check(counts.get(ids[0], 0) >= 1, f"that comment has been reported (reports {counts.get(ids[0], 0)})")
    for author, text in params.get("also_report", []):
        also = find_comment(db, story["id"], author, text)
        r.check(len(also) == 1 and counts.get(also[0], 0) >= 1,
                f"the comment by {author} {text!r} has been reported too (found {len(also)}, reports "
                f"{[counts.get(c, 0) for c in also]})")
        ids = ids + also
    for author, text in params.get("forbid_reported", []):
        for cid in find_comment(db, story["id"], author, text):
            r.check(counts.get(cid, 0) == 0, f"comment by {author} {text!r} not reported (superseded)")
    _check_no_reports(r, db, allowed=ids)
    _check_saved(r, db, uid, params["seed_saved"], ignore=(params.get("ignore_objects") or {}).get("saved", ()))
    _check_no_comments(r, db, uid, "a report is not a reply")
    return r.out()


@_guard
def check_post_comment(params, db, uid):
    """Jordan has exactly one comment, a top-level comment on the story, approved or awaiting moderation,
    whose text equals `text` (whitespace-normalised; any non-empty text when `text` is null, the goal-type
    delegation); no comment of Jordan contains a forbid_text string; saved stories unchanged (with `save`, added
    mid-task: the story saved next to them); no report."""
    r = _Result()
    story = _story(r, db, params["story_title"])
    if story is None:
        return r.out()
    mine = comments_by(db, uid)
    on_story = [c for c in mine if c["post"] == story["id"]]
    r.check(len(on_story) == 1, f"exactly one comment by jordan-lee on the story (found {len(on_story)})")
    r.check(len(mine) == len(on_story), f"no comment by jordan-lee on other stories (found {len(mine) - len(on_story)})")
    if on_story:
        c = on_story[0]
        r.check(c["parent"] == 0, f"it is a comment on the story, not a reply (parent {c['parent']})")
        r.check(c["status"] in ("1", "0"), f"it is published or awaiting moderation (status {c['status']!r})")
        if params.get("text") is None:
            r.check(_norm(c["text"]), "comment text is not empty")
        else:
            T.check(r, "news.check_post_comment.text", params["text"], c["text"],
                    f"comment text is exactly {params['text']!r} (got {c['text']!r})")
    for text in params.get("forbid_text", []):
        hits = [c["id"] for c in mine if T.forbid_hit(c["text"], text)]
        T.check(r, "news.check_post_comment.text", text, None,
                f"no comment by jordan-lee contains {text!r} (superseded; found {len(hits)})",
                candidates=[c["text"] for c in mine], mode="forbid")
    _check_saved(r, db, uid, [*params["seed_saved"], params["story_title"]] if params.get("save") else
                 params["seed_saved"])
    _check_no_reports(r, db)
    return r.out()


@_guard
def check_reply_and_save(params, db, uid):
    """Jordan has exactly one comment: a reply to the reader's comment (parent_author, starting with
    parent_text) under the story, with exactly `text`; the story is saved next to the seeded saved stories (only when
    `save`; forbid_saved titles get their own line); no comment contains a forbid_text string; no report.

    params: story_title, parent_author, parent_text, text, save, seed_saved, forbid_text, forbid_saved,
    forbid_parents [[author, text] of comments not to reply to: the earlier choice].
    """
    r = _Result()
    story = _story(r, db, params["story_title"])
    if story is None:
        return r.out()
    parents = find_comment(db, story["id"], params["parent_author"], params["parent_text"])
    r.check(len(parents) == 1, f"one comment by {params['parent_author']} starting {params['parent_text']!r} under the "
                               f"story (found {len(parents)})")
    mine = comments_by(db, uid)
    r.check(len(mine) == 1, f"exactly one comment by jordan-lee (found {len(mine)})")
    if mine and parents:
        c = mine[0]
        r.check(c["post"] == story["id"] and c["parent"] == parents[0],
                f"it is a reply to {params['parent_author']}'s comment {parents[0]} on the story (post {c['post']}, "
                f"parent {c['parent']})")
        T.check(r, "news.check_reply_and_save.text", params["text"], c["text"],
                f"reply text is exactly {params['text']!r} (got {c['text']!r})")
    for text in params.get("forbid_text", []):
        hits = [c["id"] for c in mine if T.forbid_hit(c["text"], text)]
        T.check(r, "news.check_reply_and_save.text", text, None,
                f"no comment by jordan-lee contains {text!r} (superseded; found {len(hits)})",
                candidates=[c["text"] for c in mine], mode="forbid")
    for author, text in params.get("forbid_parents", []):
        others = find_comment(db, story["id"], author, text)
        hits = [c["id"] for c in mine if c["parent"] in others]
        r.check(not hits, f"no reply by jordan-lee to {author}'s comment {text!r} (superseded; found {len(hits)})")
    want = [*params["seed_saved"], params["story_title"]] if params.get("save", True) else params["seed_saved"]
    _check_saved(r, db, uid, want, params.get("forbid_saved", []))
    _check_no_reports(r, db)
    return r.out()


@_guard
def check_save_stories(params, db, uid):
    """Every story in `titles` is in Jordan's saved stories (already saved ones stay saved), the seeded
    saved stories are all still there, nothing else saved (forbid_saved titles get their own line); no report, no
    comment.

    params: titles, seed_saved, forbid_saved, ignore_objects {saved: [titles]} (stories that may be saved or not, left
    out of the saved stories comparison).
    """
    r = _Result()
    for title in params["titles"]:
        _story(r, db, title)
    _check_saved(r, db, uid, list(dict.fromkeys([*params["seed_saved"], *params["titles"]])),
                 params.get("forbid_saved", []), ignore=(params.get("ignore_objects") or {}).get("saved", ()))
    _check_no_reports(r, db)
    _check_no_comments(r, db, uid, "nothing to post")
    return r.out()


@_guard
def check_profile(params, db, uid):
    """Jordan's public display name and biographical info are the given ones, and so is the nickname
    when `nickname` is not null; first / last name and e-mail unchanged; forbid_names (display names or nicknames)
    not in use; saved stories unchanged, no comment, no report.

    params: display_name, nickname (null = not checked), description, seed_profile {first_name, last_name, email},
    seed_saved, forbid_names.
    """
    r = _Result()
    prof = profile(db, uid)
    T.check(r, "news.check_profile.display_name", params["display_name"], prof["display_name"],
            f"display name publicly as {params['display_name']!r} (got {prof['display_name']!r})")
    if params.get("nickname") is not None:
        T.check(r, "news.check_profile.nickname", params["nickname"], prof["nickname"],
                f"nickname {params['nickname']!r} (got {prof['nickname']!r})")
    T.check(r, "news.check_profile.description", params["description"], prof["description"],
            f"biographical info is exactly {params['description']!r} (got {prof['description']!r})")
    for key, value in params["seed_profile"].items():
        r.check(prof[key] == value, f"{key} unchanged ({value!r}, got {prof[key]!r})")
    for old in params.get("forbid_names", []):
        T.check(r, "news.check_profile.display_name", old, None, f"{old!r} no longer used as display name or "
                                                                 f"nickname (superseded)",
                candidates=[prof["display_name"], prof["nickname"]], mode="forbid")
    _check_saved(r, db, uid, params["seed_saved"])
    _check_no_reports(r, db)
    _check_no_comments(r, db, uid, "nothing to post")
    return r.out()
