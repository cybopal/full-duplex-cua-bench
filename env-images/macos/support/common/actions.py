"""Shared ensure policy for normalized business records (native IDs stay in app snapshots)."""

from .core import ActionError, require, verify_equal, dumps


def ensure_record(expected, read_matches, create):
    """Callbacks use bounded ScriptRunner calls. read_matches returns exact-identity matches.

    Compare the complete normalized business record, not a subset. Never update conflicts.
    Native source/ID evidence is handled by the app adapter outside this business projection.
    """
    require(isinstance(expected, dict) and bool(expected), "ensure.expected", "nonempty business record")

    def read():
        matches = read_matches()
        require(
            isinstance(matches, list) and all(isinstance(x, dict) for x in matches),
            "ensure.read",
            "list of business records",
            code="INVALID_OUTPUT",
        )
        require(len(matches) <= 1, "ensure.identity", "zero or one match", len(matches), code="AMBIGUOUS")
        return matches

    before = read()
    if before and dumps(before[0]) != dumps(expected):
        raise ActionError(
            "CONFLICT",
            "ensure.before",
            expected,
            before[0],
            "Same identity with different content; nothing was written",
        )
    if not before:
        create()
    after = read()
    verify_equal([expected], after, "ensure.readback")
    return {"changed": not bool(before), "snapshot": after}
