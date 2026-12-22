"""Explicit normalizers only. No stripping, Unicode folding, deduplication or field dropping."""

from .core import require


def line_endings(text):
    require(isinstance(text, str), "normalize.text", "string")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def notes_plaintext(text):
    text = line_endings(text)
    return text[:-1] if text.endswith("\n") else text


def sorted_records(records, keys):
    require(
        isinstance(records, list) and all(isinstance(r, dict) and all(k in r for k in keys) for r in records),
        "normalize.records",
        "records containing sort keys",
    )
    return sorted(records, key=lambda r: tuple(r[k] for k in keys))


def unique_match(records, identity):
    hits = [r for r in records if all(r.get(k) == v for k, v in identity.items())]
    require(len(hits) <= 1, "identity", "at most one match", len(hits), code="AMBIGUOUS")
    return hits[0] if hits else None


def require_owned(record, declared_ids):
    """Application adapter must establish classification from native metadata, never from name alone."""
    require(
        record.get("kind") == "user" and record.get("writable") is True and record.get("id") in declared_ids,
        "scope",
        "declared writable user object",
        code="SCOPE_VIOLATION",
    )
    return record
