"""Files of the machine under test: one spelling for their paths, and what makes a file the same file.

A collected file entry is ``{"type", "sha256", "data", "ino", "dev", ...}``. Its identity on disk (inode, device)
and the derived views of its content (``data``, ``pdf``, ``image``, ``members``) do not say whether the file was
changed; the digest and everything else do.
"""
from __future__ import annotations

import os
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

_FILE_SCHEME = "file:"
_FILE_URL_PREFIX = "file://"
# Where the guest's file system puts a home-relative path, and the prefix under which it shows its own temporary
# directories a second time.
GUEST_HOME = "/Users/admin/"
_HOME_SHORTHAND = "~/"
_PRIVATE = "/private"
_PRIVATE_ALIASES = ("/private/tmp/", "/private/var/")
_DERIVED_FIELDS = ("ino", "dev", "data", "pdf", "image", "members")


def local_path(url: str) -> str:
    """The path of a ``file:`` URL, decoded; any other string as it is."""
    return unquote(urlsplit(url).path) if url.startswith(_FILE_SCHEME) else url


def guest_path(path: str) -> str:
    """A guest path or ``file://`` URL in the one form paths are compared in: decoded, the home directory
    expanded, ``/private`` aliases removed, normalised; empty for an empty one."""
    if not path:
        return ""
    plain = unquote(urlsplit(path).path) if path.startswith(_FILE_URL_PREFIX) else path
    if plain.startswith(_HOME_SHORTHAND):
        plain = GUEST_HOME + plain[len(_HOME_SHORTHAND):]
    if plain.startswith(_PRIVATE_ALIASES):
        plain = plain[len(_PRIVATE):]
    return os.path.normpath(plain)


def url_is_path(url: str, path: str) -> bool:
    """Whether a document URL and a path name the same file; nothing equals an empty one."""
    return bool(url and path) and guest_path(url) == guest_path(path)


def url_file_name(url: str) -> str:
    """The file name a document URL or path ends with; empty for an empty one."""
    return guest_path(url).rsplit("/", 1)[-1]


def unchanged(before: Any, after: Any) -> bool:
    """Whether both file entries exist and agree in everything but identity and derived views."""
    return bool(before and after and _stable(before) == _stable(after))


def _stable(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if key not in _DERIVED_FIELDS}
