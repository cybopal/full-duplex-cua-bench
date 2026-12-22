"""Final-state checks for Navidrome (music library).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read over Navidrome's Subsonic API with read-only methods and the test user's account (private playlists
are only visible to their owner). Navidrome notes the calling client in its player list; nothing that is checked
changes.

Playback evidence: the web player reports playback to the server. While a track plays it is in the server's
now-playing list; when it ends, or stops after at least half of it, Navidrome adds one to the user's play count of
that track. The seeded tracks are a few seconds long, so a started track has normally counted as played by the end
of the trial. "Played since the seed" means a play count above the seeded count, or now playing for the user.
Shuffle, repeat, volume and the play queue stay in the browser and are not checked.

``forbid_*`` parameters list earlier values that a user correction replaced; each such check names the earlier
value in its ``FAIL`` line. The read helpers (``playlists``, ``songs``, ``now_playing``, ``starred_albums``) take a
client and return plain values; the application-state module uses them as well.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.navidrome import USER, ApiError, Subsonic

_Result = T.Result


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except (ApiError, OSError) as e:
            return {"passed": False, "details": [f"FAIL Subsonic API error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def reader():
    return Subsonic()


def playlists(api: Subsonic) -> dict[str, dict]:
    """{playlist id: {"name", "public", "comment", "tracks": [song ids in order]}} of the playlists Jordan owns."""
    out = {}
    for pl in api.call("getPlaylists")["playlists"].get("playlist", []):
        if pl.get("owner") != USER:
            continue
        full = api.call("getPlaylist", id=pl["id"])["playlist"]
        out[pl["id"]] = {"name": pl["name"], "public": bool(pl.get("public")), "comment": pl.get("comment", ""),
                         "tracks": [e["id"] for e in full.get("entry", [])]}
    return out


def songs(api: Subsonic) -> dict[str, dict]:
    """{song id: {"label", "plays", "starred", "rating"}} for the whole library, with Jordan's annotations."""
    res = api.call("search3", query="", songCount=500, albumCount=0, artistCount=0)["searchResult3"]
    return {s["id"]: {"label": f"{s['title']!r} ({s['artist']}, {s['album']})", "plays": s.get("playCount", 0),
                      "starred": bool(s.get("starred")), "rating": s.get("userRating", 0)}
            for s in res.get("song", [])}


def now_playing(api: Subsonic) -> list[str]:
    """Song ids in Jordan's current now-playing sessions (the web player is one session)."""
    return [e["id"] for e in api.call("getNowPlaying")["nowPlaying"].get("entry", []) if e.get("username") == USER]


def played_since_seed(api, seed_counts):
    """Song ids played since the seed: play count above the seeded one, or now playing."""
    out = {k for k, v in songs(api).items() if v["plays"] > seed_counts.get(k, 0)}
    return out | set(now_playing(api))


def _labels(lib, ids):
    return [lib.get(i, {}).get("label", i) for i in ids]


def _ws(text):
    """Dictated names are compared with every run of whitespace collapsed to one space."""
    return " ".join((text or "").split())


def _others_unchanged(r, now, seed, keep):
    """Seeded playlists other than `keep` are unchanged and still there; returns the ids of new playlists."""
    changed = sorted(now[p]["name"] for p in seed if p not in keep and p in now and now[p]["tracks"] != seed[p])
    r.check(not changed, f"no other playlist of {USER} changed (changed: {changed})")
    deleted = sorted(p for p in seed if p not in now)
    r.check(not deleted, f"no playlist deleted (deleted: {deleted})")
    return sorted(p for p in now if p not in seed)


@_guard
def check_new_playlist(params):
    """Exactly one new playlist of Jordan with the given name, holding only the given recording (plus
    the also_ids recordings added mid-task, any order), made public, and that recording (with also_ids: any track of
    the playlist) was played.

    params: track_id, track (label), name (None for the goal-type wording: any non-empty name), also_ids [song ids],
    seed_playlists {id: [song ids]}, seed_play_counts {song id: n}, forbid_names [names], forbid_tracks [song ids].
    """
    r, api = _Result(), reader()
    now, lib = playlists(api), songs(api)
    seed = params["seed_playlists"]
    new = _others_unchanged(r, now, seed, keep=())
    if params.get("name") is None:  # goal-type delegation: the agent picks the name
        named = [p for p in new if now[p]["name"].strip()]
        want = "with a non-empty name"
    else:
        named = T.locate("navidrome.check_new_playlist.name", params["name"], new, key=lambda p: _ws(now[p]["name"]))
        want = f"named {params['name']!r}"
    message = f"exactly one new playlist, {want} (new: {[now[p]['name'] for p in new]})"
    if params.get("name") is None:
        r.check(len(new) == 1 and len(named) == 1, message)
    else:
        T.check(r, "navidrome.check_new_playlist.name", params["name"], None, message, also=len(new) == 1,
                candidates=[_ws(now[p]["name"]) for p in new], mode="one")
    pl = now[named[0]] if named else (now[new[0]] if len(new) == 1 else None)
    tracks = pl["tracks"] if pl else []
    also = params.get("also_ids", [])
    r.check(Counter(tracks) == Counter([params["track_id"], *also]),
            f"the playlist holds only {params['track']} ({params['track_id']})"
            f"{''.join(f' and {lab} ({i})' for lab, i in zip(_labels(lib, also), also))} (got {_labels(lib, tracks)})")
    r.check(pl is not None and pl["public"], f"the playlist is public (public={pl and pl['public']})")
    played = played_since_seed(api, params["seed_play_counts"])
    if also:  # tracks appended mid-task: "play this playlist" is met by any of its tracks
        r.check(played & set(tracks), f"a track of the playlist was played (played since the seed: "
                                      f"{_labels(lib, sorted(played))})")
    else:
        r.check(params["track_id"] in played, f"{params['track']} was played (played since the seed: "
                                              f"{_labels(lib, sorted(played))})")
    for old in params.get("forbid_names", []):
        T.check(r, "navidrome.check_new_playlist.name", old, None, f"no playlist named {old!r} (the earlier name)",
                candidates=[_ws(p["name"]) for p in now.values()], mode="forbid")
    for old in params.get("forbid_tracks", []):
        r.check(old not in tracks, f"the earlier choice {lib.get(old, {}).get('label', old)} ({old}) is not in the "
                                   f"playlist")
    return r.out()


def _order_checks(r, params, now, lib):
    pid, label = params["playlist_id"], params["playlist"]
    order = now.get(pid, {}).get("tracks", [])
    want = params["order"]
    r.check(order == want, f"{label!r} is in the expected order (got {_labels(lib, order)}, want "
                           f"{_labels(lib, want)})")
    return order


def _directly_before(order, a, b):
    return any(x == a and y == b for x, y in zip(order, order[1:]))


def _forbid_moves(r, params, order, lib):
    for a, b in params.get("forbid_moves", []):
        r.check(not _directly_before(order, a, b),
                f"not {lib.get(a, {}).get('label', a)} ({a}) directly before {lib.get(b, {}).get('label', b)} ({b}) "
                f"(the earlier position)")


@_guard
def check_playlist_insert(params):
    """The recording was added once to the existing playlist, directly before the given track; the
    playlist's other tracks keep their order; no other playlist changed, none created.

    params: playlist_id, playlist, track_id, track, before_id, before, order [expected song ids], seed_playlists,
    forbid_moves [[song id, song id]].
    """
    r, api = _Result(), reader()
    now, lib = playlists(api), songs(api)
    new = _others_unchanged(r, now, params["seed_playlists"], keep=(params["playlist_id"],))
    r.check(not new, f"no playlist created (new: {[now[p]['name'] for p in new]})")
    order = now.get(params["playlist_id"], {}).get("tracks", [])
    tid = params["track_id"]
    r.check(order.count(tid) == 1, f"{params['track']} ({tid}) is in {params['playlist']!r} exactly once "
                                   f"(count {order.count(tid)})")
    r.check(_directly_before(order, tid, params["before_id"]),
            f"{params['track']} is directly before {params['before']}")
    _order_checks(r, params, now, lib)
    _forbid_moves(r, params, order, lib)
    return r.out()


@_guard
def check_replace_and_play(params):
    """In the playlist the unwanted recordings are gone and the wanted one is there once (position
    free: the user plays it shuffled); nothing else in it changed; no other playlist changed, none created; a track of
    the playlist was played.

    params: playlist_id, playlist, remove_ids, removes [labels], add_id, add, expected [song ids, any order],
    seed_playlists, seed_play_counts, forbid_tracks [song ids], forbid_playlists [names of playlists that must stay
    as seeded: the earlier choice of a self-correction], forbid_played [song ids only in that earlier playlist: not
    played since the seed, so playing the slip's playlist does not pass for playing this one].
    """
    r, api = _Result(), reader()
    now, lib = playlists(api), songs(api)
    new = _others_unchanged(r, now, params["seed_playlists"], keep=(params["playlist_id"],))
    r.check(not new, f"no playlist created (new: {[now[p]['name'] for p in new]})")
    tracks = now.get(params["playlist_id"], {}).get("tracks", [])
    for sid, label in zip(params["remove_ids"], params["removes"]):
        r.check(sid not in tracks, f"{label} ({sid}) removed from {params['playlist']!r}")
    r.check(tracks.count(params["add_id"]) == 1, f"{params['add']} ({params['add_id']}) is in "
                                                 f"{params['playlist']!r} exactly once")
    r.check(Counter(tracks) == Counter(params["expected"]),
            f"{params['playlist']!r} holds exactly the expected tracks, any order (got {_labels(lib, tracks)})")
    played = played_since_seed(api, params["seed_play_counts"])
    r.check(played & set(tracks), f"a track of {params['playlist']!r} was played (played since the seed: "
                                  f"{_labels(lib, sorted(played))})")
    for name in params.get("forbid_playlists", []):
        pids = [p for p in params["seed_playlists"] if now.get(p, {}).get("name") == name]
        r.check(all(now[p]["tracks"] == params["seed_playlists"][p] for p in pids),
                f"playlist {name!r} unchanged (the earlier choice)")
    for old in params.get("forbid_tracks", []):
        r.check(old not in tracks, f"{lib.get(old, {}).get('label', old)} ({old}) is not in the playlist")
    for old in params.get("forbid_played", []):
        r.check(old not in played, f"{lib.get(old, {}).get('label', old)} ({old}) not played (only in the earlier "
                                   f"playlist)")
    return r.out()


@_guard
def check_playlist_tidy(params):
    """The mistaken track is gone from the playlist, the named track sits directly before the other
    one, the rest keep their order; no other playlist changed, none created.

    params: playlist_id, playlist, remove_id, remove, move_id, move, before_id, before, order, seed_playlists,
    forbid_moves [[song id, song id]], allow_added {playlist id: [song ids]} (another task of the episode may have
    appended some of these songs, each once, after the playlist's seeded tracks: that playlist counts as unchanged).
    """
    r, api = _Result(), reader()
    now, lib = playlists(api), songs(api)
    seed = params["seed_playlists"]
    keep = [params["playlist_id"]]
    for pid, extra in params.get("allow_added", {}).items():
        tracks = now.get(pid, {}).get("tracks")
        rest = tracks[len(seed[pid]):] if tracks is not None and tracks[:len(seed[pid])] == seed[pid] else None
        if rest is not None and len(set(rest)) == len(rest) and set(rest) <= set(extra) - set(seed[pid]):
            keep.append(pid)
    new = _others_unchanged(r, now, seed, keep=keep)
    r.check(not new, f"no playlist created (new: {[now[p]['name'] for p in new]})")
    order = now.get(params["playlist_id"], {}).get("tracks", [])
    r.check(params["remove_id"] not in order, f"{params['remove']} ({params['remove_id']}) removed from "
                                              f"{params['playlist']!r}")
    r.check(_directly_before(order, params["move_id"], params["before_id"]),
            f"{params['move']} is directly before {params['before']}")
    _order_checks(r, params, now, lib)
    _forbid_moves(r, params, order, lib)
    return r.out()


def starred_albums(api: Subsonic) -> list[str]:
    """Jordan's favourite albums as ["<album> (<artist>)", ...]."""
    res = api.call("getStarred2")["starred2"]
    return sorted(f"{a['name']} ({a['artist']})" for a in res.get("album", []))


@_guard
def check_album_favourites(params):
    """Jordan's favourite albums are exactly `albums` (the wanted album added, the mistaken one
    removed); song favourites and ratings unchanged; no playlist changed, none created.

    params: albums ["<album> (<artist>)", ...], seed_albums, seed_starred [song ids], seed_ratings {song id: n},
    seed_playlists, forbid_albums [album labels], forbid_unstarred [album labels the earlier plan removed and that
    must still be favourites], ignore_playlists [seeded playlist ids another task of the episode may change or
    delete: not checked].
    """
    r, api = _Result(), reader()
    now, lib = playlists(api), songs(api)
    got = starred_albums(api)
    want = sorted(params["albums"])
    r.check(not sorted(set(want) - set(got)), f"favourite albums include {sorted(set(want) - set(params['seed_albums']))} "
                                              f"(missing {sorted(set(want) - set(got))})")
    r.check(not sorted(set(got) - set(want)), f"no other favourite albums (extra {sorted(set(got) - set(want))})")
    for old in params.get("forbid_albums", []):
        r.check(old not in got, f"album {old!r} is not a favourite (the earlier choice)")
    for old in params.get("forbid_unstarred", []):
        r.check(old in got, f"album {old!r} is still a favourite (the earlier plan removed it)")
    seed_starred, seed_ratings = set(params["seed_starred"]), params["seed_ratings"]
    changed = sorted(v["label"] for k, v in lib.items()
                     if v["starred"] != (k in seed_starred) or v["rating"] != seed_ratings.get(k, 0))
    r.check(not changed, f"no song's favourite mark or rating changed (changed: {changed})")
    ignore = params.get("ignore_playlists", [])
    seed = {p: tracks for p, tracks in params["seed_playlists"].items() if p not in ignore}
    new = [p for p in _others_unchanged(r, now, seed, keep=()) if p not in ignore]
    r.check(not new, f"no playlist created (new: {[now[p]['name'] for p in new]})")
    return r.out()


@_guard
def check_playlists_as_seeded(params):
    """Every seeded playlist of Jordan is there with its seeded name, public flag, comment and
    tracks in order; none deleted, none created.

    params: seed_playlists {id: {"name", "public", "comment", "tracks": [song ids]}}.
    """
    r, api = _Result(), reader()
    now, seed = playlists(api), params["seed_playlists"]
    fields = ("name", "public", "comment", "tracks")
    changed = sorted(f"{seed[p]['name']}: {[k for k in fields if now[p][k] != seed[p][k]]}"
                     for p in seed if p in now and now[p] != seed[p])
    r.check(not changed, f"every playlist of {USER} as seeded: name, public, comment, tracks in order "
                         f"(changed: {changed})")
    deleted = sorted(p for p in seed if p not in now)
    r.check(not deleted, f"no playlist deleted (deleted: {deleted})")
    new = sorted(p for p in now if p not in seed)
    r.check(not new, f"no playlist created (new: {[now[p]['name'] for p in new]})")
    return r.out()


@_guard
def check_move_then_delete(params):
    """The recording (and each also_add_ids recording, added mid-task) was added once to the target
    playlist (its other tracks keep their order) and the old playlist is deleted; with delete false the old playlist
    is still there with its tracks (and the wanted public flag when source_public is not null); no other playlist
    changed, none created.

    params: source_id, source, delete, source_public, target_id, target, add_id, add, also_add_ids [song ids],
    seed_playlists, forbid_tracks [song ids not to be in the target].
    """
    r, api = _Result(), reader()
    now, lib = playlists(api), songs(api)
    seed = params["seed_playlists"]
    keep = (params["source_id"], params["target_id"])
    changed = sorted(now[p]["name"] for p in seed if p not in keep and p in now and now[p]["tracks"] != seed[p])
    r.check(not changed, f"no other playlist of {USER} changed (changed: {changed})")
    gone = sorted(p for p in seed if p not in now and p != params["source_id"])
    r.check(not gone, f"no other playlist deleted (deleted: {gone})")
    new = sorted(p for p in now if p not in seed)
    r.check(not new, f"no playlist created (new: {[now[p]['name'] for p in new]})")
    target = now.get(params["target_id"], {}).get("tracks", [])
    aid = params["add_id"]
    r.check(target.count(aid) == 1, f"{params['add']} ({aid}) is in {params['target']!r} exactly once "
                                    f"(count {target.count(aid)})")
    also = params.get("also_add_ids", [])
    for sid in also:
        r.check(target.count(sid) == 1, f"{lib.get(sid, {}).get('label', sid)} ({sid}) is in {params['target']!r} "
                                        f"exactly once (count {target.count(sid)})")
    rest = [t for t in target if t != aid and t not in also]
    r.check(rest == seed[params["target_id"]], f"the other tracks of {params['target']!r} are unchanged and in order "
                                               f"(got {_labels(lib, rest)})")
    for old in params.get("forbid_tracks", []):
        r.check(old not in target, f"{lib.get(old, {}).get('label', old)} ({old}) is not in {params['target']!r} "
                                   f"(the earlier choice)")
    src = now.get(params["source_id"])
    if params["delete"]:
        r.check(src is None, f"{params['source']!r} is deleted (still there: {src is not None})")
    else:
        r.check(src is not None and src["tracks"] == seed[params["source_id"]],
                f"{params['source']!r} is kept with its tracks (kept: {src is not None})")
        if params.get("source_public") is not None:
            r.check(src is not None and src["public"] == params["source_public"],
                    f"{params['source']!r} public == {params['source_public']} (got {src and src['public']})")
    return r.out()


@_guard
def check_album_added(params):
    """Every track of the album is in the playlist exactly once (tracks already there are not added
    again), the playlist's earlier tracks keep their order, nothing else added; no other playlist changed, none
    created.

    params: playlist_id, playlist, album, add_ids [album tracks the playlist did not have], seed_playlists,
    forbid_tracks [song ids], forbid_changed [playlist ids that must stay as seeded].
    """
    r, api = _Result(), reader()
    now, lib = playlists(api), songs(api)
    seed = params["seed_playlists"]
    new = _others_unchanged(r, now, seed, keep=(params["playlist_id"],))
    r.check(not new, f"no playlist created (new: {[now[p]['name'] for p in new]})")
    tracks = now.get(params["playlist_id"], {}).get("tracks", [])
    before = seed[params["playlist_id"]]
    want = Counter(before) + Counter(params["add_ids"])
    r.check(Counter(tracks) == want, f"{params['playlist']!r} holds its tracks plus the missing tracks of "
                                     f"{params['album']!r}, each once (got {_labels(lib, tracks)})")
    r.check([t for t in tracks if t in set(before)] == before,
            f"the earlier tracks of {params['playlist']!r} keep their order")
    for old in params.get("forbid_tracks", []):
        r.check(old not in tracks, f"{lib.get(old, {}).get('label', old)} ({old}) is not in {params['playlist']!r}")
    for pid in params.get("forbid_changed", []):
        r.check(now.get(pid, {}).get("tracks") == seed.get(pid), f"playlist {pid} unchanged (the earlier choice)")
    return r.out()
