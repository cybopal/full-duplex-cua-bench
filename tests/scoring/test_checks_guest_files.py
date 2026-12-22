"""Paths of the machine under test and unchanged file entries."""
import pytest

from duplexcua.scoring.checks.guest_files import (GUEST_HOME, guest_path, local_path, unchanged, url_file_name,
                                                  url_is_path)


def test_local_path_decodes_file_urls_only():
    assert local_path("file:///a/b%20c.txt") == "/a/b c.txt" and local_path("/a/b%20c") == "/a/b%20c"
    with pytest.raises(AttributeError):
        local_path(None)


def test_guest_paths_are_compared_in_one_form():
    assert guest_path("file:///work/My%20Deck.odp") == "/work/My Deck.odp"
    assert guest_path("~/a/../b.odp") == GUEST_HOME + "b.odp"
    assert guest_path("/private/tmp/a/../b.odt") == "/tmp/b.odt" and guest_path("/private/var/x/") == "/var/x"
    assert guest_path("/private/etc/x") == "/private/etc/x"
    assert guest_path("") == "" and guest_path(None) == ""
    with pytest.raises(AttributeError):
        guest_path(5)


def test_urls_and_paths():
    assert url_is_path("file:///private/tmp/x.odp", "/tmp/x.odp")
    assert not url_is_path("", "/tmp/x.odp") and not url_is_path("file:///tmp/x.odp", "")
    assert url_file_name("file:///work/Deck.odp") == "Deck.odp" and url_file_name("bare.odt") == "bare.odt"
    assert url_file_name("") == ""


def test_unchanged_ignores_identity_and_derived_views():
    entry = {"type": "file", "sha256": "a", "ino": 1, "dev": 2, "data": "x", "pdf": {}, "image": {}, "members": []}
    assert unchanged(entry, {"type": "file", "sha256": "a", "ino": 9})
    assert not unchanged(entry, {**entry, "sha256": "b"}) and not unchanged(entry, {**entry, "locked": True})
    assert not unchanged({}, {}) and not unchanged(None, entry)
