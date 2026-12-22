"""Checks on a music library whose playlists a task edits: a playlist created, filled, trimmed or exported.

The section holds ``native``: ``{"complete", "tracks": [{"id", "title", "location", "duration", ...}],
"playlists": [{"id", "name", "members": [track id], "smart"}]}`` next to the collected ``files``; the entry of
an audio file carries ``audio``: ``{"pcm_sha256", ...}``, the digest of its decoded samples.

Every function returns all of its checks or, when the library cannot be read, raises before the first one.
A new playlist's name is compared in the name tier.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .guest_files import local_path, unchanged
from .native_rows import keyed
from .plain_text import file_bytes
from .registry import Check, check, register
from .sections import collected, initial_state

AUDIO_CHECK_PREFIX = "audio_preserved:"
_UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")
_LEGACY_ENCODING = "mac_roman"


def _by_id(rows: Any) -> dict[Any, Any]:
    return {row["id"]: row for row in rows}


def _without(mapping: Mapping[Any, Any], key: Any) -> dict[Any, Any]:
    return {k: v for k, v in mapping.items() if k != key}


@dataclass(frozen=True)
class _Library:
    """Tracks and playlists by id, after and before the trial, and the section they were read from."""

    tracks: dict[Any, Any]
    tracks_before: dict[Any, Any]
    playlists: dict[Any, Any]
    playlists_before: dict[Any, Any]
    data: Any

    @property
    def files(self) -> Any:
        """The files collected after the trial; an error when none were collected."""
        return self.data["files"]

    @property
    def new_playlists(self) -> list[Any]:
        return [row for ident, row in self.playlists.items() if ident not in self.playlists_before]

    @property
    def new_tracks(self) -> list[Any]:
        return [row for ident, row in self.tracks.items() if ident not in self.tracks_before]

    def playlist_before(self, name: str) -> Any:
        """The first initial playlist called ``name``; an error when there is none."""
        return next(row for row in self.playlists_before.values() if row["name"] == name)


def _opened(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[list[Check], _Library | None]:
    """``native_complete`` and, when it holds, the checks on the initial tracks and the library."""
    data, initial = collected(state, params).data, collected(initial_state(state), params).data
    library, before = data.get("native") or {}, initial.get("native") or {}
    checks = [check("native_complete", library.get("complete") is True and before.get("complete") is True)]
    if not checks[0]["ok"]:
        return checks, None
    opened = _Library(_by_id(library["tracks"]), _by_id(before["tracks"]),
                      _by_id(library["playlists"]), _by_id(before["playlists"]), data)
    checks.append(check("library_tracks_preserved",
                        all(opened.tracks.get(ident) == row for ident, row in opened.tracks_before.items())))
    for row in opened.tracks_before.values():
        checks.append(check(AUDIO_CHECK_PREFIX + row["id"],
                            unchanged(data["files"].get(row["location"]), initial["files"].get(row["location"]))))
    return checks, opened


def listed_paths(entry: Mapping[str, Any], location: str) -> list[str]:
    """The absolute paths a playlist file at ``location`` lists, in order.

    The file is UTF-16 with a byte order mark, UTF-8, or else read in the legacy Mac encoding; comment lines
    are skipped, ``file:`` URLs decoded, relative entries resolved against the file's directory. Raises on
    binary content.
    """
    raw = file_bytes(entry)
    if b"\0" in raw and not raw.startswith(_UTF16_MARKS):
        raise ValueError("binary playlist file")
    try:
        text = raw.decode("utf-16" if raw.startswith(_UTF16_MARKS) else "utf-8-sig")
    except UnicodeDecodeError:
        if raw.startswith(_UTF16_MARKS):
            raise
        text = raw.decode(_LEGACY_ENCODING)
    paths = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        listed = local_path(line)
        if not listed.startswith("/"):
            listed = str(PurePosixPath(location).parent / listed)
        paths.append(posixpath.normpath(listed))
    return paths


@register("store_music.playlist_trimmed")
def playlist_trimmed(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """Tracks were removed from the playlist ``playlist_name`` and the result exported to ``output``.

    ``native_complete``            both libraries were read completely; alone when it fails
    ``library_tracks_preserved``   every initial track is unchanged
    ``audio_preserved:<id>``       per initial track: its audio file is unchanged
    ``playlist_removal_only``      the playlist lost exactly its tracks titled as ``removed_titles`` lists,
                                   the other playlists are the initial ones, no track is new
    ``m3u_members_order``          the file ``output`` exists and lists the locations of the remaining
                                   tracks, in order

    Parameters: ``section``, ``playlist_name``, ``removed_titles``, ``output``. Raises when the playlist does
    not exist initially or the export is not a playlist file.
    """
    checks, library = _opened(state, params)
    if library is None:
        return checks
    source = library.playlist_before(params["playlist_name"])
    kept = [member for member in source["members"]
            if library.tracks_before[member]["title"] not in params["removed_titles"]]
    checks.append(check("playlist_removal_only",
                        library.playlists.get(source["id"]) == dict(source, members=kept)
                        and _without(library.playlists, source["id"])
                        == _without(library.playlists_before, source["id"])
                        and not library.new_tracks))
    exported = library.files.get(params["output"], {})
    paths = listed_paths(exported, params["output"]) if exported else []
    checks.append(check("m3u_members_order",
                        bool(exported) and paths == [library.tracks[member]["location"] for member in kept]))
    return checks


def _is_imported(playlist: Mapping[str, Any], added: list[Any], files: Any, digest: str) -> bool:
    """Whether the only new track decodes to the samples ``digest`` and is the playlist's only member."""
    track = added[0] if len(added) == 1 else {}
    entry = files.get(track.get("location", ""), {})
    return (len(added) == 1 and entry.get("audio", {}).get("pcm_sha256") == digest
            and track.get("duration", 0) > 0 and playlist.get("members") == [track.get("id")])


@register("store_music.playlist_created")
def playlist_created(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """A new playlist ``playlist_name`` holding an imported audio file or a selection of another playlist.

    ``native_complete``, ``library_tracks_preserved``, ``audio_preserved:<id>``   as for ``playlist_trimmed``
    ``existing_playlists_preserved``   every initial playlist is unchanged
    ``one_target_playlist``            exactly one playlist is new and it is named ``playlist_name``
    ``real_audio_import``              with ``audio_pcm_sha256``: exactly one track is new, its file decodes
                                       to these samples, it has a duration and is the playlist's only member
    ``<selection["check"]>``           with ``selection``: no track is new and the playlist's members are the
                                       tracks of the initial playlist ``selection["playlist"]`` whose title
                                       contains ``selection["title_contains"]``, in any order

    Parameters: ``section``, ``playlist_name``, one of ``audio_pcm_sha256`` and ``selection``. Raises when the
    playlist of ``selection`` does not exist initially.
    """
    checks, library = _opened(state, params)
    if library is None:
        return checks
    checks.append(check("existing_playlists_preserved",
                        all(library.playlists.get(ident) == row for ident, row in library.playlists_before.items())))
    new, added = library.new_playlists, library.new_tracks
    playlist = new[0] if len(new) == 1 else {}
    checks.append(check("one_target_playlist",
                        len(new) == 1 and name_equal(params["playlist_name"], playlist.get("name"), rules=MACOS_RULES)))
    if "audio_pcm_sha256" in params:
        checks.append(check("real_audio_import",
                            _is_imported(playlist, added, library.files, params["audio_pcm_sha256"])))
    else:
        selection = params["selection"]
        source = library.playlist_before(selection["playlist"])
        wanted = [member for member in source["members"]
                  if selection["title_contains"] in library.tracks_before[member]["title"]]
        members = playlist.get("members", [])
        checks.append(check(selection["check"],
                            not added and len(members) == len(wanted) and set(members) == set(wanted)))
    return checks


@register("store_music.import_and_empty_playlist")
def import_and_empty_playlist(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """Two playlists are new: ``playlist_name`` with an imported audio file and ``empty_playlist`` without
    members. Each is the only new playlist with that name.

    ``one_target_playlist``   exactly these two playlists are new, and neither is smart
    ``real_audio_import``     as for ``playlist_created``
    ``<empty_check>``         the playlist ``empty_playlist`` is not smart and has no members

    Parameters: ``section``, ``playlist_name``, ``audio_pcm_sha256``, ``empty_playlist``, ``empty_check``.
    Raises unless both libraries were read completely and every track and playlist has an id of its own.
    """
    data = collected(state, params).data
    library, before = data["native"], collected(initial_state(state), params).data["native"]
    if library["complete"] is not True or before["complete"] is not True:
        raise ValueError("the library was not read completely")
    playlists_before, playlists = keyed(before["playlists"]), keyed(library["playlists"])
    tracks_before, tracks = keyed(before["tracks"]), keyed(library["tracks"])
    new = [row for ident, row in playlists.items() if ident not in playlists_before]
    added = [row for ident, row in tracks.items() if ident not in tracks_before]
    filled_name, empty_name = params["playlist_name"], params["empty_playlist"]
    found = {name: [row for row in new if name_equal(name, row["name"], rules=MACOS_RULES)]
             for name in (filled_name, empty_name)}
    named = {name: rows[0] for name, rows in found.items() if len(rows) == 1}
    empty = named.get(empty_name, {})
    return [check("one_target_playlist", len(new) == 2 and len(named) == 2
                  and named[filled_name] is not named[empty_name] and all(row["smart"] is False for row in new)),
            check("real_audio_import",
                  _is_imported(named.get(filled_name, {}), added, data["files"], params["audio_pcm_sha256"])),
            check(params["empty_check"], empty.get("smart") is False and empty.get("members") == [])]
