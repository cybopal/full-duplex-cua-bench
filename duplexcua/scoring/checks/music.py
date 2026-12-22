"""Checks on a music library: tracks, playlists and playlist exports.

The section holds ``native``: ``{"complete", "tracks": [{"id", "title", "artist", "location", "duration"}],
"playlists": [{"id", "name", "members": [track id], "smart"}]}`` next to the collected ``files``.

Conditions registered here (for ``evidence.conditions``):

``playlists_as_declared``   the library is well formed; every playlist of ``playlists`` (``{name: [track
                            title]}``) exists once, is not smart and lists these titles in order; every such
                            title is one track with a duration whose file has the digest ``hashes`` gives for
                            the fixture ``track_fixtures[title]``; every track's file exists
``exports_absent``          no file of ``exports`` (``{playlist name: path}``) exists
"""
from __future__ import annotations

import posixpath
from typing import Any, Iterator, Mapping
from urllib.parse import unquote, urlsplit

from .evidence import condition
from .plain_text import file_bytes
from .registry import Check, check, register
from .sections import Collected, collected, initial_state

EXPORT_CHECK_PREFIX = "m3u_exact_name_order:"
_REQUIRED_FIELDS = (("tracks", ("id", "title", "artist", "location", "duration")),
                    ("playlists", ("id", "name", "members", "smart")))
_UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")
_LOCAL_HOSTS = ("", "localhost")


def well_formed(library: Mapping[str, Any]) -> bool:
    """Whether a collected library is complete: every track and playlist has its fields and a unique id,
    and every playlist is a list of known tracks with a boolean ``smart``."""
    if library.get("complete") is not True:
        return False
    for collection, required in _REQUIRED_FIELDS:
        rows = library.get(collection)
        if not isinstance(rows, list) or any(not all(name in row for name in required) for row in rows):
            return False
        if len({row["id"] for row in rows}) != len(rows):
            return False
    ids = {track["id"] for track in library["tracks"]}
    return all(isinstance(playlist["members"], list) and all(member in ids for member in playlist["members"])
               and type(playlist["smart"]) is bool for playlist in library["playlists"])


def playlist_file_paths(entry: Mapping[str, Any], location: str) -> list[str]:
    """The absolute local paths an M3U playlist file at ``location`` lists, in order.

    Relative entries are resolved against the playlist's directory, ``file:`` URLs are decoded. Raises on
    binary content and on entries that point to another host.
    """
    raw = file_bytes(entry)
    if b"\0" in raw and not raw.startswith(_UTF16_MARKS):
        raise ValueError("binary playlist file")
    try:
        text = raw.decode("utf-16" if raw.startswith(_UTF16_MARKS) else "utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("mac_roman")
    paths = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("file:"):
            url = urlsplit(line)
            if url.netloc not in _LOCAL_HOSTS:
                raise ValueError("remote playlist entry")
            line = unquote(url.path)
        elif "://" in line:
            raise ValueError("remote playlist entry")
        if not line.startswith("/"):
            line = posixpath.join(posixpath.dirname(location), line)
        paths.append(posixpath.normpath(line))
    return paths


@condition("playlists_as_declared")
def _playlists_are_as_declared(side: Collected, params: Mapping[str, Any]) -> bool:
    files, library = side.data.get("files", {}), side.data.get("native", {})
    if not well_formed(library):
        return False
    tracks = {track["id"]: track for track in library["tracks"]}
    for name, titles in params["playlists"].items():
        playlists = [playlist for playlist in library["playlists"] if playlist["name"] == name]
        if (len(playlists) != 1 or playlists[0]["smart"]
                or [tracks[member]["title"] for member in playlists[0]["members"]] != titles):
            return False
    for title, fixture in params["track_fixtures"].items():
        hits = [track for track in library["tracks"] if track["title"] == title]
        if (len(hits) != 1 or not hits[0]["duration"] > 0
                or files.get(hits[0]["location"], {}).get("sha256") != params["hashes"][fixture]):
            return False
    return all(files.get(track["location"], {}).get("type") == "file" for track in library["tracks"])


@condition("exports_absent")
def _exports_are_absent(side: Collected, params: Mapping[str, Any]) -> bool:
    files = side.data.get("files", {})
    return all(path not in files for path in params["exports"].values())


@register("music.playlists_exported")
def playlists_exported(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The library is untouched and each playlist of ``exports`` was exported to its file.

    ``native_inventory``             the final library is well formed
    ``whole_library_preserved``      the tracks are the initial ones
    ``all_lists_preserved``          the playlists are the initial ones
    ``m3u_exact_name_order:<name>``  per entry of ``exports`` (``{playlist name: path}``, in its order): the
                                     file exists and lists the locations of the playlist's tracks, in order

    Parameters: ``section``, ``exports``. Raises when a library or the files were not collected, when a
    playlist of ``exports`` did not exist initially, or when an export is not a local playlist file.
    """
    data, before = collected(state, params).data, collected(initial_state(state), params).data
    files = data["files"]
    library, initial_library = data["native"], before["native"]
    yield check("native_inventory", well_formed(library))
    tracks = {track["id"]: track for track in library["tracks"]}
    initial_tracks = {track["id"]: track for track in initial_library["tracks"]}
    playlists = {playlist["id"]: playlist for playlist in library["playlists"]}
    initial_playlists = {playlist["id"]: playlist for playlist in initial_library["playlists"]}
    yield check("whole_library_preserved", tracks == initial_tracks)
    yield check("all_lists_preserved", playlists == initial_playlists)
    for name, path in params["exports"].items():
        playlist = next(p for p in initial_library["playlists"] if p["name"] == name)
        wanted = [initial_tracks[member]["location"] for member in playlist["members"]]
        yield check(EXPORT_CHECK_PREFIX + name, path in files and playlist_file_paths(files[path], path) == wanted)
