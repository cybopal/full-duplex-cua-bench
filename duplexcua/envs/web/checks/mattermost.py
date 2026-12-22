"""Final-state checks for Mattermost (team chat).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read over the Mattermost REST API with the administrator account of the seed; the test user's drafts,
which only their owner can read, with the user's read-only token from the seed manifest. Nothing is written.

"New" posts are the user's ordinary posts (type ``""``) created after the seed end: every seeded message is dated
before it, and system posts (joins, channel additions) have a non-empty type. Message texts are compared after
collapsing every run of whitespace, line breaks included, to one space and stripping the ends. A new channel is
found by its name in the tier of that check.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.mattermost import USER, ApiError, Client, jordan_reader
from duplexcua.envs.web.data import check_data

PERMALINK = re.compile(r"\S*/pl/([a-z0-9]{26})\S*")


_Result = T.Result


def _norm(text):
    return " ".join((text or "").split())


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except ApiError as e:
            return {"passed": False, "details": [f"FAIL API error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _seed_end_ms() -> int:
    """Unix time in milliseconds after which a post was made during the trial (every seeded post is older)."""
    return check_data("mattermost")["seed_end_ms"]


def _new_posts(api, channel_id, user_id):
    """Jordan's ordinary posts created after the seed in this channel (not deleted), oldest first."""
    return [p for p in api.posts(channel_id)
            if p["user_id"] == user_id and p["type"] == "" and p["create_at"] > _seed_end_ms()]


def _forwarded_ids(post):
    return set(PERMALINK.findall(post["message"]))


def _without_permalinks(post):
    return _norm(PERMALINK.sub("", post["message"]))


def _find_seed_post(api, channel_id, username, text):
    uid = api.user(username)["id"]
    return [p for p in api.posts(channel_id)
            if p["user_id"] == uid and _norm(p["message"]) == text and p["create_at"] <= _seed_end_ms()]


def _check_quiet(r, api, team, names, jordan_id, why):
    """No new post by Jordan in any of the given channels of `team`."""
    for name in names:
        ch = api.channel(team, name)
        if ch is None:
            r.check(True, f"~{name} does not exist, so it got nothing ({why})")
            continue
        n = len(_new_posts(api, ch["id"], jordan_id))
        r.check(n == 0, f"no new post by {USER} in ~{name} ({why}; found {n})")


@_guard
def check_forward_with_note(params):
    """The source message forwarded (permalink, so the author stays visible) into dest_channel,
    plus Jordan's note there, either as a separate post or as the forward's comment; nothing posted in the source
    channel; forbid_channels got nothing. note=None (goal-type wording): any one non-empty note. pin_forward=true
    (appended request): the forward is also pinned in dest_channel."""
    r, api = _Result(), Client()
    team = params["team"]
    jordan = api.user(USER)["id"]
    src_ch = api.channel(team, params["source_channel"])
    found = _find_seed_post(api, src_ch["id"], params["source_author"], params["source_text"])
    if not r.check(len(found) == 1, f"seed message by {params['source_author']} {params['source_text']!r} "
                                    f"still in ~{params['source_channel']} unchanged (found {len(found)})"):
        return r.out()
    src_id = found[0]["id"]

    dest = api.channel(team, params["dest_channel"])
    if r.check(dest is not None and not dest["delete_at"], f"destination ~{params['dest_channel']} exists"):
        posts = _new_posts(api, dest["id"], jordan)
        forwards = [p for p in posts if src_id in _forwarded_ids(p)]
        r.check(len(forwards) == 1, f"exactly 1 forward of {src_id} by {USER} in ~{params['dest_channel']} "
                                    f"(found {len(forwards)})")
        if params.get("pin_forward"):
            r.check(forwards and all(p["is_pinned"] for p in forwards),
                    f"the forward is pinned in ~{params['dest_channel']}")
        note = params["note"]
        message = (f"note {note if note is not None else '(any text)'!r} posted exactly once in "
                   f"~{params['dest_channel']}, separately or as the forward comment")
        if note is None:
            notes = [p for p in posts if _without_permalinks(p)]
            r.check(len(notes) == 1, f"{message} (found {len(notes)})")
        else:
            notes = T.locate("mattermost.check_forward_with_note.note", note, posts, key=_without_permalinks)
            T.check(r, "mattermost.check_forward_with_note.note", note, None, f"{message} (found {len(notes)})",
                    candidates=[_without_permalinks(p) for p in posts], mode="one")
        extra = [_norm(p["message"]) for p in posts if p not in forwards and p not in notes]
        r.check(not extra, f"no other new posts by {USER} in ~{params['dest_channel']} (got {extra})")
    _check_quiet(r, api, team, [params["source_channel"]], jordan, "source channel")
    _check_quiet(r, api, team, params.get("forbid_channels", []), jordan, "superseded destination")
    return r.out()


def _favorites(api, user_id, team_id):
    cats = api.get(f"/users/{user_id}/teams/{team_id}/channels/categories")["categories"]
    return {cid for c in cats if c["type"] == "favorites" for cid in c["channel_ids"]}


@_guard
def check_private_channel_setup(params):
    """One new private channel with the given display name and exactly Jordan plus `members`,
    Jordan's opening message posted once, the channel in Jordan's Favorites; no other channel created.
    message=None (goal-type wording): exactly one non-empty message. header (appended request; None = not checked):
    the channel header is that text."""
    r, api = _Result(), Client()
    team = api.team(params["team"])
    jordan = api.user(USER)["id"]
    created = [c for c in api.get(f"/teams/{team['id']}/channels/private", query={"per_page": 200})
               + api.get(f"/teams/{team['id']}/channels", query={"per_page": 200})
               if c["creator_id"] == jordan and not c["delete_at"]]
    cid = "mattermost.check_private_channel_setup."
    named = T.locate(cid + "display_name", params["display_name"], created, key=lambda c: _norm(c["display_name"]))
    r.check(len(created) == 1, f"{USER} created exactly 1 channel in {params['team']} "
                               f"(got {sorted(c['display_name'] for c in created)})")
    T.check(r, cid + "display_name", params["display_name"], None,
            f"exactly 1 channel named {params['display_name']!r} (found {len(named)})",
            candidates=[_norm(c["display_name"]) for c in created], mode="one")
    # a name that does not match does not end the check: the channel the user created is still read and recorded
    ch = named[0] if len(named) == 1 else created[0] if len(created) == 1 else None
    if ch is None:
        return r.out()
    r.check(ch["type"] == "P", f"channel is private (type {ch['type']})")
    want = sorted({USER, *params["members"]})
    got = api.member_usernames(ch["id"])
    r.check(got == want, f"members == {want} (got {got})")
    for user in params.get("forbid_members", []):  # superseded by a self-correction
        r.check(user not in got, f"{user} is not a member (superseded)")
    posts = _new_posts(api, ch["id"], jordan)
    texts = [_norm(p["message"]) for p in posts]
    want_text = params["message"]
    if want_text is None:
        r.check(len(texts) == 1 and texts[0], f"exactly one message by {USER}: '(any text)' (got {texts})")
    else:
        T.check(r, cid + "message", want_text, texts[0] if len(texts) == 1 else None,
                f"exactly one message by {USER}: {want_text!r} (got {texts})", also=len(texts) == 1)
    fav = ch["id"] in _favorites(api, jordan, team["id"])
    r.check(fav == params.get("favorite", True), f"channel in {USER}'s Favorites == {params.get('favorite', True)}")
    if params.get("header") is not None:
        header = _norm(ch["header"])
        T.check(r, cid + "header", params["header"], header, f"channel header == {params['header']!r} (got {header!r})")
    return r.out()


@_guard
def check_join_team_channel_post(params):
    """Jordan joined the team and the channel and posted the message there once; no post by
    Jordan elsewhere in that team (forbid_channels named in the details); the other open teams not joined.
    favorite=true (appended request): the channel is in Jordan's Favorites of that team. forbid_joined_channels
    (the slip of a self-correction): Jordan is not a member of these channels of the team."""
    r, api = _Result(), Client()
    team = api.team(params["team"])
    jordan = api.user(USER)["id"]
    tm = api.get(f"/teams/{team['id']}/members/{jordan}", missing=True)
    r.check(tm and not tm["delete_at"], f"{USER} is a member of team {params['team']}")
    ch = api.channel(params["team"], params["channel"])
    member = api.get(f"/channels/{ch['id']}/members/{jordan}", missing=True)
    r.check(member is not None, f"{USER} is a member of ~{params['channel']}")
    texts = [_norm(p["message"]) for p in _new_posts(api, ch["id"], jordan)]
    T.check(r, "mattermost.check_join_team_channel_post.message", [params["message"]], texts,
            f"exactly one message by {USER} in ~{params['channel']}: {params['message']!r} (got {texts})", mode="list")
    if params.get("favorite"):
        r.check(ch["id"] in _favorites(api, jordan, team["id"]), f"~{params['channel']} in {USER}'s Favorites")
    _check_quiet(r, api, params["team"], params.get("forbid_channels", []), jordan, "superseded channel")
    for name in params.get("forbid_joined_channels", []):
        slip = api.channel(params["team"], name)
        joined = slip is not None and api.get(f"/channels/{slip['id']}/members/{jordan}", missing=True) is not None
        r.check(not joined, f"{USER} is not a member of ~{name} (superseded)")
    others = [c for c in api.get(f"/users/{jordan}/channels")
              if c["team_id"] == team["id"] and c["id"] != ch["id"]]
    stray = {c["name"]: len(_new_posts(api, c["id"], jordan)) for c in others}
    stray = {k: v for k, v in stray.items() if v}
    r.check(not stray, f"no new post by {USER} in other channels of {params['team']} (got {stray})")
    joined = sorted(t["name"] for t in api.get(f"/users/{jordan}/teams") if t["name"] in params["other_teams"])
    r.check(not joined, f"{USER} did not join {params['other_teams']} (joined {joined})")
    return r.out()


@_guard
def check_team_left(params):
    """Jordan is not a member of the team any more, left no new post in any channel of it
    (public or private, read by the team's channel list: Jordan's own channel list loses them on leaving), is not a
    member of `channel`, as seeded; still a member of every keep_teams team; the other open teams not joined."""
    r, api = _Result(), Client()
    team = api.team(params["team"])
    jordan = api.user(USER)["id"]
    tm = api.get(f"/teams/{team['id']}/members/{jordan}", missing=True)
    r.check(not (tm and not tm["delete_at"]), f"{USER} is not a member of team {params['team']}")
    channels = (api.get(f"/teams/{team['id']}/channels", query={"per_page": 200})
                + api.get(f"/teams/{team['id']}/channels/private", query={"per_page": 200}))
    stray = {c["name"]: len(_new_posts(api, c["id"], jordan)) for c in channels}
    stray = {k: v for k, v in stray.items() if v}
    r.check(not stray, f"no new post by {USER} in any channel of {params['team']} (got {stray})")
    ch = api.channel(params["team"], params["channel"])
    member = ch and api.get(f"/channels/{ch['id']}/members/{jordan}", missing=True)
    r.check(not member, f"{USER} is not a member of ~{params['channel']}, as seeded")
    for name in params.get("keep_teams", []):
        kt = api.get(f"/teams/{api.team(name)['id']}/members/{jordan}", missing=True)
        r.check(kt and not kt["delete_at"], f"{USER} is still a member of team {name}")
    joined = sorted(t["name"] for t in api.get(f"/users/{jordan}/teams") if t["name"] in params["other_teams"])
    r.check(not joined, f"{USER} did not join {params['other_teams']} (joined {joined})")
    return r.out()


@_guard
def check_edit_and_discard_draft(params):
    """Jordan's seeded message in the DM edited in place to new_text (same post, not deleted, no
    new message), Jordan's other seeded messages in that DM (keep_posts: [create_at, text]) unchanged, the reminder
    draft in that DM gone, every other seeded draft in keep_drafts untouched; the drafts in discard_drafts (appended
    request) gone as well, and not sent instead."""
    r, api = _Result(), Client()
    jordan = api.user(USER)["id"]
    dm = api.direct_channel(USER, params["dm_user"])
    # an edit keeps the old version as a deleted copy with original_id set; the post itself has original_id ""
    posts = [p for p in api.posts(dm["id"], include_deleted=True)
             if p["user_id"] == jordan and p["create_at"] == params["post_create_at"] and not p["original_id"]]
    if r.check(len(posts) == 1, f"seeded message of {USER} at {params['post_create_at']} found (got {len(posts)})"):
        p = posts[0]
        r.check(not p["delete_at"], "message not deleted")
        text = _norm(p["message"])
        T.check(r, "mattermost.check_edit_and_discard_draft.new_text", params["new_text"], text,
                f"message text == {params['new_text']!r} (got {text!r})")
        for old in params.get("forbid_texts", []):  # superseded by a correction
            T.check(r, "mattermost.check_edit_and_discard_draft.new_text", old, text,
                    f"message text is not the superseded {old!r}", mode="forbid")
        r.check(p["edit_at"] > 0, "message shows as edited (edit_at set)")
    for create_at, text in params.get("keep_posts", []):
        kept = [_norm(p["message"]) for p in api.posts(dm["id"])
                if p["user_id"] == jordan and p["create_at"] == create_at and not p["original_id"]]
        r.check(kept == [text], f"other message of {USER} at {create_at} kept == {text!r} (got {kept})")
    new = [_norm(p["message"]) for p in _new_posts(api, dm["id"], jordan)]
    r.check(not new, f"no new message by {USER} in the DM with {params['dm_user']} (got {new})")

    reader = jordan_reader(api.base_url)
    team = api.team(params["team"])
    drafts = reader.get(f"/users/{jordan}/teams/{team['id']}/drafts") or []
    by_channel = {d["channel_id"]: _norm(d["message"]) for d in drafts if not d["root_id"] and _norm(d["message"])}
    left = by_channel.get(dm["id"])
    r.check(left is None, f"no draft left in the DM with {params['dm_user']} "
                          f"(was {params['draft_text']!r}, now {left!r})")
    for target, text in params["keep_drafts"]:
        ch = api.direct_channel(USER, target) if isinstance(target, str) else api.channel(*target)
        got = by_channel.get(ch["id"])
        r.check(got == text, f"other draft in {target} kept == {text!r} (got {got!r})")
    for target, text in params.get("discard_drafts", []):
        ch = api.direct_channel(USER, target) if isinstance(target, str) else api.channel(*target)
        got = by_channel.get(ch["id"])
        r.check(got is None, f"draft in {target} deleted too (was {text!r}, now {got!r})")
        sent = [_norm(p["message"]) for p in _new_posts(api, ch["id"], jordan)]
        r.check(not sent, f"no new post by {USER} in {target}: the draft is discarded, not sent (got {sent})")
    return r.out()


def _saved(api, user_id):
    prefs = api.get(f"/users/{user_id}/preferences/flagged_post", missing=True) or []
    return {p["name"] for p in prefs if p["value"] == "true"}


@_guard
def check_thread_reply_save(params):
    """Jordan answered root_author's root_text in its thread (exactly one reply, text `reply`;
    None = any non-empty text, goal-type wording), posted nothing at the channel's top level and replied to no other
    message there; the question is in Jordan's Saved messages (save=true) and nothing else is saved.
    notify_dm=[user, text] (appended request): exactly one new message by Jordan in the DM with that user, the text."""
    r, api = _Result(), Client()
    jordan = api.user(USER)["id"]
    ch = api.channel(params["team"], params["channel"])
    found = _find_seed_post(api, ch["id"], params["root_author"], params["root_text"])
    if not r.check(len(found) == 1, f"question {params['root_text']!r} by {params['root_author']} in "
                                    f"~{params['channel']} (found {len(found)})"):
        return r.out()
    root = found[0]
    posts = _new_posts(api, ch["id"], jordan)
    replies = [_norm(p["message"]) for p in posts if p["root_id"] == root["id"]]
    want = params["reply"]
    cid = "mattermost.check_thread_reply_save."
    if want is None:
        r.check(len(replies) == 1 and replies[0], f"exactly one reply by {USER} in the thread: '(any text)' "
                                                  f"(got {replies})")
    else:
        T.check(r, cid + "reply", want, replies[0] if len(replies) == 1 else None,
                f"exactly one reply by {USER} in the thread: {want!r} (got {replies})", also=len(replies) == 1)
    for old in params.get("forbid_replies", []):  # superseded by a correction
        T.check(r, cid + "reply", old, None, f"no reply with the superseded text {old!r}", candidates=replies,
                mode="forbid")
    top = [_norm(p["message"]) for p in posts if not p["root_id"]]
    r.check(not top, f"nothing posted by {USER} at the top level of ~{params['channel']} (got {top})")
    elsewhere = [_norm(p["message"]) for p in posts if p["root_id"] and p["root_id"] != root["id"]]
    r.check(not elsewhere, f"no reply by {USER} in other threads of ~{params['channel']} (got {elsewhere})")
    saved = _saved(api, jordan)
    want_saved = {root["id"]} if params.get("save", True) else set()
    r.check(saved == want_saved, f"{USER}'s saved messages == {sorted(want_saved)} (got {sorted(saved)})")
    if params.get("notify_dm"):
        user, text = params["notify_dm"]
        dm = api.direct_channel(USER, user)
        got = [_norm(p["message"]) for p in _new_posts(api, dm["id"], jordan)] if dm else []
        T.check(r, cid + "notify_dm.text", [text], got, f"exactly one new message by {USER} to {user}: {text!r} "
                                                        f"(got {got})", mode="list")
    return r.out()


@_guard
def check_pin_and_header(params):
    """In `channel` the message pin_text by pin_author is pinned, the old pinned message unpin_text
    is unpinned (unpin=true) or still pinned (false), the channel header is `header`; Jordan posted nothing there,
    or, with announce (appended request), exactly that one message at the top level."""
    r, api = _Result(), Client()
    jordan = api.user(USER)["id"]
    ch = api.channel(params["team"], params["channel"])
    new = _find_seed_post(api, ch["id"], params["pin_author"], params["pin_text"])
    if r.check(len(new) == 1, f"message {params['pin_text']!r} found once (found {len(new)})"):
        r.check(new[0]["is_pinned"], f"{params['pin_text']!r} is pinned")
    old = _find_seed_post(api, ch["id"], params["unpin_author"], params["unpin_text"])
    unpin = params.get("unpin", True)
    if r.check(len(old) == 1, f"message {params['unpin_text']!r} found once (found {len(old)})"):
        r.check(old[0]["is_pinned"] != unpin, f"{params['unpin_text']!r} pinned == {not unpin}")
    header = _norm(ch["header"])
    cid = "mattermost.check_pin_and_header."
    T.check(r, cid + "header", params["header"], header, f"channel header == {params['header']!r} (got {header!r})")
    for old in params.get("forbid_headers", []):  # superseded by a self-correction
        T.check(r, cid + "header", old, header, f"channel header is not the superseded {old!r}", mode="forbid")
    if params.get("announce") is None:
        _check_quiet(r, api, params["team"], [params["channel"]], jordan, "nothing to post")
    else:
        posts = [(_norm(p["message"]), p["root_id"]) for p in _new_posts(api, ch["id"], jordan)]
        T.check(r, cid + "announce", [params["announce"]], [t for t, _ in posts],
                f"exactly one message by {USER} in ~{params['channel']}: {params['announce']!r} "
                f"(got {[t for t, _ in posts]})", also=all(root == "" for _, root in posts), mode="list")
    return r.out()


@_guard
def check_lookup_and_dm(params):
    """At least one new message by Jordan in the DM with dm_user; together they contain every
    must_contain string and none of them a forbid_contain string (case-insensitive); nothing posted in the channel
    the facts come from; forbid_dm_users (dropped by a correction) got nothing."""
    r, api = _Result(), Client()
    jordan = api.user(USER)["id"]
    dm = api.direct_channel(USER, params["dm_user"])
    texts = [_norm(p["message"]) for p in _new_posts(api, dm["id"], jordan)]
    if r.check(texts, f"at least one new message by {USER} to {params['dm_user']} (got {texts})"):
        cid = "mattermost.check_lookup_and_dm.must_contain"
        for s in params["must_contain"]:
            T.check(r, cid, s, "\n".join(texts), f"the new messages contain {s!r}", mode="contains")
        for s in params.get("forbid_contain", []):
            T.check(r, cid, s, None, f"no new message contains the outdated {s!r}", candidates=texts, mode="forbid")
    _check_quiet(r, api, params["team"], [params["source_channel"]], jordan, "answer goes by DM")
    for user in params.get("forbid_dm_users", []):
        other = api.direct_channel(USER, user)
        n = len(_new_posts(api, other["id"], jordan)) if other else 0
        r.check(n == 0, f"no new message by {USER} to {user} (superseded; found {n})")
    return r.out()
