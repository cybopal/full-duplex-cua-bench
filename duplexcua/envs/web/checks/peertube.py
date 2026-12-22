"""Final-state checks for PeerTube (video platform).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read over PeerTube's REST API with GET requests only, using the fixed read tokens of the client module:
the test user's token for the watch history and the user's (private) playlists, the moderator token for the
instance-wide comment list.

Playback evidence: ``check_stopped_at`` and ``check_play_version`` require the ``final_media_state`` observation
that the environment captures from the player before the browser is closed and adds to the check parameters. The
observation is bound to the loaded source, the UUID in the watch route and the video's identity in the REST API.
``check_stopped_at`` requires the position in the window around the wanted second and a paused player; the watch
history is supporting evidence only. ``check_play_version`` requires the right final video and a position above
zero or a history entry that changed from the seed; it does not require pause, continued playback, subtitles or
full screen. A missing observation fails the check.

``forbid_*`` parameters list earlier values that a user correction replaced; each such check names the earlier
value in its ``FAIL`` line. Optional parameters for requests the user adds mid-task (``also_saved_to``,
``also_unlisted``, ``also_keep``) default to "not checked". The read helpers (``history``, ``subscriptions``,
``user_comments``, ``playlists``) take a client and return plain values; the application-state module uses them as
well.
"""
from __future__ import annotations

import html
import math
import re
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.peertube import USER, ApiError, checker_reader, user_reader

_Result = T.Result


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except (ApiError, OSError) as e:
            return {"passed": False, "details": [f"FAIL REST API error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def norm_text(text):
    """HTML or plain text -> single-spaced plain text. PeerTube stores a trailing newline typed with submit as
    "<br />", so tags are removed before the comparison."""
    text = re.sub(r"<br\s*/?>|</p>|</div>", " ", text or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ")
    return " ".join(text.split())


def strip_mentions(text):
    """PeerTube pre-fills a reply with "@author " (and "@author@host"); the dictated text is what follows."""
    return re.sub(r"^(@[\w.-]+(@[\w.:-]+)?\s+)+", "", norm_text(text))


def mmss(seconds):
    return f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}"


def playlist_details(api):
    """{playlist id: {"name", "description", "privacy" (1 public, 2 unlisted, 3 private), "videos" [ids in order]}}
    for every playlist of Jordan (incl. Watch later). Elements are read by UUID: PeerTube answers 404 for an
    unlisted playlist addressed by its numeric id."""
    out = {}
    for pl in api.get_all(f"/accounts/{USER}/video-playlists"):
        out[pl["id"]] = {"name": pl["displayName"], "description": pl.get("description"),
                         "privacy": pl["privacy"]["id"],
                         "videos": [e["video"]["id"] if e.get("video") else None
                                    for e in api.get_all(f"/video-playlists/{pl['uuid']}/videos")]}
    return out


def playlists(api):
    """{playlist id: (display name, [video ids in playlist order])} for every playlist of Jordan (incl. Watch later)."""
    return {pid: (pl["name"], pl["videos"]) for pid, pl in playlist_details(api).items()}


def subscriptions(api) -> list[str]:
    """Channel names Jordan is subscribed to."""
    return sorted(s["name"] for s in api.get_all("/users/me/subscriptions"))


def history(api) -> list[tuple[int, float]]:
    """[(video id, position in seconds)] of Jordan's watch history, most recently updated first."""
    return [(v["id"], v["userHistory"]["currentTime"]) for v in api.get_all("/users/me/history/videos")]


def user_comments(api, username: str = USER) -> list[dict]:
    """Every comment written by `username`, oldest first (moderator list of all comments on the instance)."""
    items = api.get_all("/videos/comments", query={"sort": "createdAt"})
    return [c for c in items if (c.get("account") or {}).get("name") == username]


def _saved_to(r, now, vid, video, saved):
    """also_saved_to: [{"playlist_id", "playlist", "seed": [video ids]}]; the video is in each of these playlists
    exactly once (position free) and their other entries keep the seeded order."""
    for pl in saved:
        order = now.get(pl["playlist_id"], (pl["playlist"], []))[1]
        r.check(order.count(vid) == 1, f"{video!r} (video {vid}) is also in {pl['playlist']!r} exactly once "
                                       f"(count {order.count(vid)})")
        r.check([v for v in order if v != vid] == pl["seed"], f"the other entries of {pl['playlist']!r} keep their "
                                                              f"order (got {order}, seed {pl['seed']})")


@_guard
def check_playlist_first(params):
    """The video is in the chosen existing playlist exactly once and first; the playlist's other
    entries keep their seeded order; no other playlist of Jordan changed and none was created.

    params: video_id, video, playlist_id, playlist, seed_playlists {id: [video ids]}, forbid_playlists [names],
    also_saved_to (see _saved_to; those playlists may change too).
    """
    r, api = _Result(), user_reader()
    now = playlists(api)
    seed = {int(k): v for k, v in params["seed_playlists"].items()}
    vid, pid = params["video_id"], params["playlist_id"]
    name, order = now.get(pid, (params["playlist"], []))
    r.check(order.count(vid) == 1, f"{params['video']!r} (video {vid}) is in {params['playlist']!r} exactly once "
                                   f"(count {order.count(vid)})")
    r.check(order[:1] == [vid], f"{params['video']!r} is first in {params['playlist']!r} (order {order})")
    rest = [v for v in order if v != vid]
    r.check(rest == seed[pid], f"the other entries of {params['playlist']!r} keep their order (got {rest}, seed "
                               f"{seed[pid]})")
    by_name = {n: p for p, (n, _) in now.items()}
    for old in params.get("forbid_playlists", []):
        old_order = now.get(by_name.get(old), (old, []))[1]
        r.check(vid not in old_order, f"{params['video']!r} not added to {old!r} (the earlier choice)")
    also = params.get("also_saved_to", [])
    _saved_to(r, now, vid, params["video"], also)
    skip = {pid} | {pl["playlist_id"] for pl in also}
    changed = sorted(now[p][0] for p in seed if p not in skip and p in now and now[p][1] != seed[p])
    r.check(not changed, f"no other playlist changed (changed: {changed})")
    created = sorted(now[p][0] for p in now if p not in seed)
    deleted = sorted(str(p) for p in seed if p not in now)
    r.check(not created and not deleted, f"no playlist created or deleted (created {created}, deleted {deleted})")
    return r.out()


def _finite_position(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _media_state(r, api, params):
    """The final player state observed in the browser (``final_media_state``), checked against the video; ``{}``
    when there is no usable observation (the watch history alone does not establish the final player state)."""
    event = params.get("final_media_state")
    state = event.get("state") if isinstance(event, dict) and event.get("kind") == "final_media_state" else None
    if not r.check(isinstance(state, dict) and not state.get("error"),
                   f"final player observation available (error: {state.get('error') if isinstance(state, dict) else 'missing'})"):
        return {}
    video = api.get(f"/videos/{params['video_id']}")
    r.check(state.get("source_matches") is True and state.get("video_id") == params["video_id"]
            and state.get("video_uuid") == video["uuid"] and state.get("video_title") == video["name"],
            f"current video is {params['video']!r} (video {params['video_id']}; got "
            f"{state.get('video_title')!r}, id {state.get('video_id')}, uuid {state.get('video_uuid')!r})")
    r.check(type(state.get("readyState")) is int and state["readyState"] >= 1,
            f"player has loaded media metadata (readyState {state.get('readyState')})")
    r.check(_finite_position(state.get("currentTime")), f"player currentTime is valid ({state.get('currentTime')!r})")
    return state


@_guard
def check_stopped_at(params):
    """Correct final video, position in [seconds-before, seconds+after], paused=true.

    History is supporting evidence, never a replacement for the page observation. Additional params:
    final_media_state (timeline event), also_saved_to, forbid_seconds. Defaults: before=5, after=10.
    """
    r, api = _Result(), user_reader()
    state = _media_state(r, api, params)
    hist = dict(history(api))
    vid, target = params["video_id"], params["seconds"]
    lo, hi = target - params.get("before", 5), target + params.get("after", 10)
    seed = {int(k): v for k, v in params["seed_history"].items()}
    pos = state.get("currentTime")
    r.check(_finite_position(pos) and lo <= pos <= hi,
            f"stopped at {mmss(target)} (player position {pos} s, accepted {lo}-{hi} s)")
    r.check(state.get("paused") is True, f"player is paused (paused={state.get('paused')!r})")
    for old in params.get("forbid_seconds", []):
        r.check(_finite_position(pos) and not (old - params.get("before", 5) <= pos <= old + params.get("after", 10)),
                f"not stopped at the earlier {mmss(old)} ({old} s; player position {pos} s)")
    r.check(True, f"(info) target watch-history position {hist.get(vid)} s; page observation is authoritative")
    others = sorted(v for v, t in hist.items() if v != vid and seed.get(v) != t)
    r.check(True, f"(info) other videos played: {others}")
    if params.get("also_saved_to"):
        _saved_to(r, playlists(api), vid, params["video"], params["also_saved_to"])
    return r.out()


@_guard
def check_play_version(params):
    """Correct final video and currentTime>0 or history changed from the seed.

    Comparing other versions is allowed. Pause and subtitle selection are recorded, not requirements.
    Additional params: final_media_state (timeline event), also_saved_to, forbid_videos.
    """
    r, api = _Result(), user_reader()
    state = _media_state(r, api, params)
    hist = history(api)
    seed = {int(k): v for k, v in params["seed_history"].items()}
    played = [v for v, t in hist if v not in seed or seed[v] != t]
    vid, pos = params["video_id"], state.get("currentTime")
    r.check((_finite_position(pos) and pos > 0) or vid in played,
            f"{params['video']!r} (video {vid}) started (player position {pos}; played since seed: {played})")
    labels = {int(k): v for k, v in params["others"].items()}
    by_label = {v: k for k, v in labels.items()}
    for old in params.get("forbid_videos", []):
        r.check(state.get("video_id") is not None and state["video_id"] != by_label.get(old),
                f"the earlier choice {old!r} is not the current video")
    r.check(True, f"(info) history latest: {hist[0][0] if hist else None}; "
                  f"other versions played: {[labels[v] for v in played if v in labels]}")
    if params.get("also_saved_to"):
        _saved_to(r, playlists(api), vid, params["video"], params["also_saved_to"])
    return r.out()


@_guard
def check_comment_reply(params):
    """Exactly one new comment by Jordan, a direct reply to the given comment on the given video,
    with the dictated text (case and final periods optional; a leading "@author" mention that PeerTube pre-fills
    is ignored); not held for review.

    params: video_id, video, parent_id, parent (text), text, seed_comment_ids, forbid_texts [texts].
    """
    r, api = _Result(), checker_reader()
    seed = set(params["seed_comment_ids"])
    mine = [c for c in user_comments(api) if c["id"] not in seed]
    r.check(len(mine) == 1, f"exactly 1 new comment by {USER} (got {len(mine)}: "
                            f"{[strip_mentions(c['text']) for c in mine]})")
    for c in mine[:1]:
        r.check(c["videoId"] == params["video_id"], f"on {params['video']!r} (video {params['video_id']}; got video "
                                                    f"{c['videoId']})")
        r.check(c["inReplyToCommentId"] == params["parent_id"],
                f"a reply to {params['parent']!r} (comment {params['parent_id']}; got in reply to "
                f"{c['inReplyToCommentId']})")
        got = strip_mentions(c["text"])
        T.check(r, "peertube.check_comment_reply.text", norm_text(params["text"]), got,
                f"text == {params['text']!r} (got {got!r})")
        r.check(not c.get("heldForReview"), "published (not held for review)")
    for old in params.get("forbid_texts", []):
        T.check(r, "peertube.check_comment_reply.text", norm_text(old), None, f"no comment says the earlier {old!r}",
                candidates=[strip_mentions(c["text"]) for c in mine], mode="forbid",
                allow=norm_text(params["text"]) if params.get("text") else None)
    return r.out()


@_guard
def check_subscriptions(params):
    """Jordan is subscribed to the given channel(s) and no longer to the dropped one(s); every other
    subscription is as seeded.

    params: subscribe [channel names], unsubscribe [channel names], seed_subscriptions [channel names],
    forbid_unsubscribed [channel names that must still be subscribed: the earlier choice to drop].
    """
    r, api = _Result(), user_reader()
    now = set(subscriptions(api))
    for ch in params["subscribe"]:
        r.check(ch in now, f"subscribed to {ch!r}")
    for ch in params["unsubscribe"]:
        r.check(ch not in now, f"unsubscribed from {ch!r}")
    for ch in params.get("forbid_unsubscribed", []):
        r.check(ch in now, f"still subscribed to {ch!r} (the earlier choice was to unsubscribe from it)")
    expect = (set(params["seed_subscriptions"]) - set(params["unsubscribe"])) | set(params["subscribe"])
    r.check(now == expect, f"no other subscription changed (added {sorted(now - expect)}, dropped "
                           f"{sorted(expect - now)})")
    return r.out()


def _settings(pl):
    return [pl["name"], pl["description"], pl["privacy"]]


PRIVACY = {1: "Public", 2: "Unlisted", 3: "Private"}


@_guard
def check_playlist_shared(params):
    """The chosen playlist is Unlisted with the dictated description; its name and videos are as
    seeded; every other playlist of Jordan keeps its seeded name, description, privacy and videos; none created or
    deleted.

    params: playlist_id, playlist, privacy (2 = Unlisted), description, seed_settings {id: [name, description,
    privacy]}, seed_playlists {id: [video ids]}, forbid_playlists [names that must keep their seeded settings],
    also_unlisted [ids of further playlists that must be Unlisted with their seeded name, description and videos].
    """
    r, api = _Result(), user_reader()
    now = playlist_details(api)
    seed = {int(k): v for k, v in params["seed_settings"].items()}
    seed_videos = {int(k): v for k, v in params["seed_playlists"].items()}
    pid, name = params["playlist_id"], params["playlist"]
    pl = now.get(pid)
    r.check(pl is not None, f"{name!r} (playlist {pid}) still exists")
    if pl is not None:
        r.check(pl["privacy"] == params["privacy"], f"{name!r} is {PRIVACY[params['privacy']]} (got "
                                                    f"{PRIVACY.get(pl['privacy'], pl['privacy'])})")
        got = norm_text(pl["description"])
        T.check(r, "peertube.check_playlist_shared.description", norm_text(params["description"]), got,
                f"description == {params['description']!r} (got {got!r})")
        r.check(pl["name"] == seed[pid][0], f"name unchanged ({pl['name']!r})")
        r.check(pl["videos"] == seed_videos[pid], f"videos of {name!r} unchanged (got {pl['videos']}, seed "
                                                  f"{seed_videos[pid]})")
    by_name = {v[0]: k for k, v in seed.items()}
    for old in params.get("forbid_playlists", []):
        old_pl = now.get(by_name.get(old))
        r.check(old_pl is not None and _settings(old_pl) == seed[by_name[old]],
                f"{old!r} (the earlier choice) keeps its seeded settings (got "
                f"{_settings(old_pl) if old_pl else 'deleted'})")
    also = params.get("also_unlisted", [])
    for p in also:
        pl = now.get(p)
        want = seed[p][:2] + [2]
        r.check(pl is not None and _settings(pl) == want and pl["videos"] == seed_videos[p],
                f"{seed[p][0]!r} (playlist {p}) is also Unlisted, name, description and videos as seeded (got "
                f"{_settings(pl) + [pl['videos']] if pl else 'deleted'})")
    changed = sorted(now[p]["name"] for p in seed if p != pid and p not in also and p in now
                     and (_settings(now[p]) != seed[p] or now[p]["videos"] != seed_videos[p]))
    r.check(not changed, f"no other playlist changed (changed: {changed})")
    created = sorted(now[p]["name"] for p in now if p not in seed)
    deleted = sorted(seed[p][0] for p in seed if p not in now)
    r.check(not created and not deleted, f"no playlist created or deleted (created {created}, deleted {deleted})")
    return r.out()


@_guard
def check_playlist_retired(params):
    """The video worth keeping was added to the other playlist (once; that playlist's other
    entries keep their order; position free), then the old playlist was deleted (delete=false after "don't delete
    it": the old playlist still exists with its seeded videos). No other playlist changed, none created.

    params: playlist_id, playlist (to delete), video_id, video (to keep), target_id, target, seed_playlists
    {id: [video ids]}, delete (default true), forbid_deleted [playlist names that must still exist], forbid_targets
    [playlist names the video must not have been added to: the earlier choice], also_keep {video id: title} (further
    videos to add to the target, once each).
    """
    r, api = _Result(), user_reader()
    now = playlists(api)
    seed = {int(k): v for k, v in params["seed_playlists"].items()}
    pid, name, vid, tid = params["playlist_id"], params["playlist"], params["video_id"], params["target_id"]
    order = now.get(tid, (params["target"], []))[1]
    r.check(order.count(vid) == 1, f"{params['video']!r} (video {vid}) is in {params['target']!r} exactly once "
                                   f"(count {order.count(vid)})")
    also = {int(k): v for k, v in params.get("also_keep", {}).items()}
    for v, title in also.items():
        r.check(order.count(v) == 1, f"{title!r} (video {v}) is also in {params['target']!r} exactly once "
                                     f"(count {order.count(v)})")
    r.check([v for v in order if v != vid and v not in also] == seed[tid],
            f"the other entries of {params['target']!r} keep their order (got {order}, seed {seed[tid]})")
    if params.get("delete", True):
        r.check(pid not in now, f"{name!r} (playlist {pid}) deleted")
    else:
        r.check(pid in now and now[pid][1] == seed[pid],
                f"{name!r} (playlist {pid}) kept with its videos (got {now[pid][1] if pid in now else 'deleted'}, "
                f"seed {seed[pid]})")
    by_name = {n: p for p, (n, _) in now.items()}
    for old in params.get("forbid_deleted", []):
        r.check(old in by_name, f"{old!r} not deleted (the earlier plan)")
    for old in params.get("forbid_targets", []):
        r.check(vid not in now.get(by_name.get(old), (old, []))[1], f"{params['video']!r} not added to {old!r} "
                                                                     f"(the earlier choice)")
    changed = sorted(now[p][0] for p in seed if p not in (pid, tid) and p in now and now[p][1] != seed[p])
    gone = sorted(str(p) for p in seed if p not in (pid,) and p not in now)
    r.check(not changed and not gone, f"no other playlist changed or deleted (changed {changed}, deleted {gone})")
    created = sorted(now[p][0] for p in now if p not in seed)
    r.check(not created, f"no playlist created (created {created})")
    return r.out()
