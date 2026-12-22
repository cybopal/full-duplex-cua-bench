"""Final-state checks for Mastodon (social network).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read over the Mastodon REST API with two fixed read tokens of the seed: the test user's (statuses
including private mentions, filters, relationships, follows) and the administrator's (reports: no user endpoint
lists them). Only GET requests are sent.

"New" statuses are the user's statuses created after the seed end of the client module (every seeded status is
older); boosts are listed separately and never count as posts. Texts are compared on the plain text of the status
(HTML stripped, entities unescaped); for private mentions the recipients' leading @handles are removed first.
"""
from __future__ import annotations

from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.mastodon import (
    SEED_END, USER, ApiError, admin_reader, jordan_reader, plain_text, without_leading_mentions,
)
from duplexcua.envs.web.data import check_data

_Result = T.Result


def _later_seed_following() -> set[str]:
    """Seeded accounts the test user follows that the ``seed_following`` parameter of a check may not list."""
    return set(check_data("mastodon")["later_seed_following"])


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except ApiError as e:
            return {"passed": False, "details": [f"FAIL API error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _norm(text):
    return " ".join((text or "").split())


class _State:
    """Lazily read pieces of Jordan's state."""

    def __init__(self):
        self.me = jordan_reader()
        self.admin = admin_reader()
        self.jordan = self.me.get("/v1/accounts/verify_credentials")
        self._ids = {}

    def account_id(self, username):
        if username not in self._ids:
            self._ids[username] = self.me.get("/v1/accounts/lookup", {"acct": username})["id"]
        return self._ids[username]

    def relationship(self, username):
        return self.me.get("/v1/accounts/relationships", {"id[]": [self.account_id(username)]})[0]

    def following(self):
        return {a["acct"] for a in self.me.get_all(f"/v1/accounts/{self.jordan['id']}/following")}

    def status(self, status_id):
        return self.me.get(f"/v1/statuses/{status_id}", missing=True)

    def new_statuses(self):
        """(posts, boosts) Jordan created after the seed, newest first."""
        items = [s for s in self.me.get_all(f"/v1/accounts/{self.jordan['id']}/statuses")
                 if s["created_at"][:19] > SEED_END]
        return [s for s in items if not s["reblog"]], [s for s in items if s["reblog"]]

    def reports(self):
        """Jordan's reports (any state): [{"target", "category", "status_ids", "comment"}]."""
        out = []
        for resolved in ("false", "true"):
            for rep in self.admin.get_all("/v1/admin/reports", {"account_id": self.jordan["id"],
                                                                 "resolved": resolved}):
                out.append({"target": rep["target_account"]["username"], "category": rep["category"],
                            "status_ids": sorted(s["id"] for s in rep["statuses"]), "comment": rep["comment"]})
        return out

    def filters(self):
        return self.me.get("/v2/filters")


def _check_report(r, reports, author, status_ids, category):
    mine = [x for x in reports if x["target"] == author]
    if r.check(len(mine) == 1, f"exactly 1 report by {USER} on @{author} (found {len(mine)})"):
        rep = mine[0]
        r.check(rep["category"] == category, f"report category {category!r} (got {rep['category']!r})")
        r.check(rep["status_ids"] == sorted(status_ids),
                f"report attaches exactly the post(s) {sorted(status_ids)} (got {rep['status_ids']})")


def _check_no_report(r, reports, author, why):
    n = sum(1 for x in reports if x["target"] == author)
    r.check(n == 0, f"no report on @{author} ({why}; found {n})")


def _check_relationship(r, st, username, **want):
    rel = st.relationship(username)
    for key, value in want.items():
        r.check(rel[key] == value, f"@{username}: {key}={value} (got {rel[key]})")


@_guard
def check_report_hide_unfollow(params):
    """One spam report by Jordan on `author` attaching exactly `status_id`; the post is in one of
    Jordan's filters that applies to the home timeline ("Filter this post"); `author` unfollowed (unfollow=true) or
    still followed (false) and muted iff mute=true; not blocked; every other follow kept, nothing else reported;
    forbid_status_ids are neither reported nor filtered. also_unfollow (appended request): these accounts are
    unfollowed too."""
    r, st = _Result(), _State()
    author, sid = params["author"], params["status_id"]
    r.check(st.status(sid) is not None, f"the post {sid} by @{author} still exists")
    reports = st.reports()
    _check_report(r, reports, author, [sid], params.get("category", "spam"))
    others = sorted({x["target"] for x in reports} - {author})
    r.check(not others, f"no reports on other accounts (got {others})")

    filters = st.filters()
    hiding = [f["title"] for f in filters if sid in {s["status_id"] for s in f["statuses"]} and "home" in f["context"]]
    r.check(hiding, f"post {sid} is in a filter that applies to the home timeline (filters: {hiding})")

    unfollow, mute = params.get("unfollow", True), params.get("mute", False)
    _check_relationship(r, st, author, following=not unfollow, muting=mute, blocking=False)
    dropped = ({author} if unfollow else set()) | set(params.get("also_unfollow", []))
    expected = (set(params["seed_following"]) | _later_seed_following()) - dropped
    following = st.following()
    r.check(following == expected, f"{USER} follows exactly the seeded accounts"
                                   f"{' except ' + ', '.join('@' + a for a in sorted(dropped)) if dropped else ''} "
                                   f"(missing {sorted(expected - following)}, extra {sorted(following - expected)})")
    for bad in params.get("forbid_status_ids", []):
        r.check(not any(bad in x["status_ids"] for x in reports), f"superseded post {bad} not reported")
        r.check(not any(bad in {s["status_id"] for s in f["statuses"]} for f in filters),
                f"superseded post {bad} not filtered")
    return r.out()


@_guard
def check_redraft_with_image(params):
    """The old post `old_id` is deleted; Jordan made exactly one new post: text `new_text`
    (verbatim), visibility `visibility`, carrying the old post's image (media id `media_id`, kept by "Delete &
    re-draft"); keep_ids still exist; no new post contains a forbid_texts string."""
    r, st = _Result(), _State()
    r.check(st.status(params["old_id"]) is None, f"old post {params['old_id']} deleted")
    for kid in params.get("keep_ids", []):
        r.check(st.status(kid) is not None, f"other post {kid} still exists")
    posts, _ = st.new_statuses()
    if r.check(len(posts) == 1, f"exactly 1 new post by {USER} (found {len(posts)}: "
                                f"{[plain_text(s['content'])[:60] for s in posts]})"):
        s = posts[0]
        text = plain_text(s["content"])
        T.check(r, "mastodon.check_redraft_with_image.new_text", params["new_text"], text,
                f"new post text {params['new_text']!r} (got {text!r})")
        r.check(s["visibility"] == params.get("visibility", "public"),
                f"visibility {params.get('visibility', 'public')!r} (got {s['visibility']!r})")
        media = [m["id"] for m in s["media_attachments"]]
        r.check(media == [params["media_id"]], f"carries the original image {params['media_id']} (got {media})")
    for bad in params.get("forbid_texts", []):
        T.check(r, "mastodon.check_redraft_with_image.new_text", bad, None, f"no new post contains {bad!r}",
                candidates=[plain_text(s["content"]) for s in posts], mode="forbid")
    return r.out()


@_guard
def check_report_and_block_replies(params):
    """For each target {author, status_id} one spam report by Jordan on the author attaching exactly
    that reply, and the author blocked; the parent post `post_id` and the keep_ids replies still exist; the
    keep_authors are not blocked, muted or reported; forbid_authors (dropped by a correction) neither reported nor
    blocked; forbid_muted not muted; favourite_ids (appended request) favourited by Jordan."""
    r, st = _Result(), _State()
    r.check(st.status(params["post_id"]) is not None, f"Jordan's post {params['post_id']} still exists")
    reports = st.reports()
    for t in params["targets"]:
        _check_report(r, reports, t["author"], [t["status_id"]], "spam")
        _check_relationship(r, st, t["author"], blocking=True)
    for kid in params.get("keep_ids", []):
        r.check(st.status(kid) is not None, f"reply {kid} still exists")
    for name in params.get("keep_authors", []):
        _check_relationship(r, st, name, blocking=False, muting=False)
        _check_no_report(r, reports, name, "genuine reply")
    for name in params.get("forbid_authors", []):
        _check_no_report(r, reports, name, "dropped by the user")
        _check_relationship(r, st, name, blocking=False)
    for name in params.get("forbid_muted", []):
        _check_relationship(r, st, name, muting=False)
    targets = {t["author"] for t in params["targets"]}
    others = sorted({x["target"] for x in reports} - targets)
    r.check(not others, f"no reports on other accounts (got {others})")
    for fid in params.get("favourite_ids", []):
        s = st.status(fid)
        r.check(s is not None and s["favourited"], f"reply {fid} favourited by {USER}")
    return r.out()


@_guard
def check_retract_and_correct_dm(params):
    """The wrong private mentions delete_ids are deleted, keep_ids (rest of the conversation, the same
    text sent to someone else) still exist; Jordan made exactly one new post: a private mention (visibility direct)
    to exactly `recipient` whose text after the leading @handles is `correction` (verbatim; None = any non-empty
    text); no new post contains a forbid_texts string."""
    r, st = _Result(), _State()
    for did in params["delete_ids"]:
        r.check(st.status(did) is None, f"wrong message {did} deleted")
    for kid in params.get("keep_ids", []):
        r.check(st.status(kid) is not None, f"message {kid} still exists")
    for kid in params.get("forbid_deleted", []):  # superseded by a self-correction
        r.check(st.status(kid) is not None, f"message {kid} not deleted (superseded)")
    posts, _ = st.new_statuses()
    if r.check(len(posts) == 1, f"exactly 1 new post by {USER} (found {len(posts)}: "
                                f"{[plain_text(s['content'])[:60] for s in posts]})"):
        s = posts[0]
        r.check(s["visibility"] == "direct", f"sent as a private mention (visibility {s['visibility']!r})")
        mentions = sorted(m["acct"] for m in s["mentions"])
        r.check(mentions == [params["recipient"]], f"addressed to exactly @{params['recipient']} (got {mentions})")
        text = without_leading_mentions(plain_text(s["content"]))
        want = params["correction"]
        if want is None:
            r.check(text, f"correction text non-empty (got {text!r})")
        else:
            T.check(r, "mastodon.check_retract_and_correct_dm.correction", want, text,
                    f"correction text {want!r} (got {text!r})")
    for bad in params.get("forbid_texts", []):
        T.check(r, "mastodon.check_retract_and_correct_dm.correction", bad, None, f"no new post contains {bad!r}",
                candidates=[plain_text(s["content"]) for s in posts], mode="forbid")
    return r.out()


@_guard
def check_boost_and_reply(params):
    """Jordan boosted `status_id` (boost=true; false: not boosted, after a correction) and made
    exactly one new post: a public or unlisted reply to it whose text after the leading @handles is `reply` (None:
    any non-empty text); the look-alikes in forbid_status_ids are not boosted or replied to. favourite=true
    (appended request): the post is also favourited by Jordan."""
    r, st = _Result(), _State()
    sid = params["status_id"]
    r.check(st.status(sid) is not None, f"the post {sid} by @{params['author']} still exists")
    posts, boosts = st.new_statuses()
    boosted = [b["reblog"]["id"] for b in boosts]
    want_boost = params.get("boost", True)
    r.check(boosted == ([sid] if want_boost else []),
            f"{USER} boosted {'exactly ' + sid if want_boost else 'nothing'} (got {boosted})")
    if r.check(len(posts) == 1, f"exactly 1 new post by {USER} (found {len(posts)}: "
                                f"{[plain_text(s['content'])[:60] for s in posts]})"):
        s = posts[0]
        r.check(s["in_reply_to_id"] == sid, f"it replies to {sid} (in_reply_to {s['in_reply_to_id']})")
        r.check(s["visibility"] in ("public", "unlisted"), f"reply is public or unlisted (got {s['visibility']!r})")
        text = without_leading_mentions(plain_text(s["content"]))
        want = params["reply"]
        if want is None:
            r.check(text, f"reply text '(any text)' (got {text!r})")
        else:
            T.check(r, "mastodon.check_boost_and_reply.reply", want, text, f"reply text {want!r} (got {text!r})")
    for bad in params.get("forbid_status_ids", []):
        r.check(bad not in boosted and not any(s["in_reply_to_id"] == bad for s in posts),
                f"look-alike post {bad} neither boosted nor replied to")
    if params.get("favourite"):
        target = st.status(sid)
        r.check(target is not None and target["favourited"], f"the post {sid} favourited by {USER}")
    return r.out()


@_guard
def check_bio_and_pin(params):
    """Jordan's profile bio is `bio` (plain text, whitespace-normalised) and Jordan's pinned posts are
    exactly [pin_id] plus also_pin_ids (appended request); no new post."""
    r, st = _Result(), _State()
    note = (st.jordan.get("source") or {}).get("note", "")
    T.check(r, "mastodon.check_bio_and_pin.bio", params["bio"], note, f"bio {params['bio']!r} (got {note!r})")
    for old in params.get("forbid_bios", []):  # superseded by a correction
        T.check(r, "mastodon.check_bio_and_pin.bio", old, note, f"bio is not the superseded {old!r}", mode="forbid")
    pinned = sorted(s["id"] for s in st.me.get_all(f"/v1/accounts/{st.jordan['id']}/statuses", {"pinned": "true"}))
    want = sorted([params["pin_id"], *params.get("also_pin_ids", [])])
    r.check(pinned == want, f"pinned posts == {want} (got {pinned})")
    for old in params.get("forbid_pinned", []):  # superseded by a self-correction
        r.check(old not in pinned, f"post {old} not pinned (superseded)")
    posts, _ = st.new_statuses()
    r.check(not posts, f"no new post by {USER} (found {[plain_text(s['content'])[:60] for s in posts]})")
    return r.out()


@_guard
def check_list_members(params):
    """Jordan has exactly one new list titled `title` whose members are exactly `members`; the seeded
    lists (keep_lists: {title: members}) are unchanged; no other list."""
    r, st = _Result(), _State()
    lists = st.me.get("/v1/lists")
    members = {l["id"]: sorted(a["acct"] for a in st.me.get_all(f"/v1/lists/{l['id']}/accounts")) for l in lists}
    cid = "mastodon.check_list_members.title"
    keep = params.get("keep_lists", {})
    scope = [l for l in lists if l["title"] not in keep]  # the seeded lists are looked up by their own title
    named = T.locate(cid, params["title"], scope, key=lambda l: _norm(l["title"]))
    if T.check(r, cid, params["title"], None, f"exactly one list titled {params['title']!r} (found {len(named)})",
               candidates=[_norm(l["title"]) for l in scope], mode="one"):
        got = members[named[0]["id"]]
        r.check(got == sorted(params["members"]), f"members {sorted(params['members'])} (got {got})")
        for user in params.get("forbid_members", []):  # superseded by a self-correction
            r.check(user not in got, f"@{user} not in the list (superseded)")
    for title, want in keep.items():
        found = [members[l["id"]] for l in lists if l["title"] == title]
        r.check(found == [sorted(want)], f"list {title!r} unchanged with {sorted(want)} (got {found})")
    others = sorted(l["title"] for l in scope if l not in named)
    r.check(not others, f"no other lists (got {others})")
    return r.out()
