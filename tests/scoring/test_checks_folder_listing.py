"""New names in a listed folder."""
from duplexcua.scoring.checks import folder_listing  # noqa: F401 - registers the function
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PARAMS = {"listing": "desk", "name": "desk_as_expected", "added": ["Trip Plan.pdf"], "forbidden": ["Plan.pdf"]}
BEFORE = ["a.txt", "b.txt"]


def listed(now, before=BEFORE, **params):
    state = {"desk": now, "initial": {"desk": before}}
    (result,) = RUNNER.run("x", state, [{"fn": "folder_listing.names_added", "params": {**PARAMS, **params}}], "")["checks"]
    return result["ok"], bool(result.get("evidence_missing"))


def test_exactly_the_wanted_names_are_new():
    assert listed([*BEFORE, "Trip Plan.pdf"]) == (True, False)
    assert listed(["trip-plan.pdf", *BEFORE]) == (True, False)
    assert listed(["trip-plan.pdf", *BEFORE], literal_separators=True) == (False, False)
    assert listed(BEFORE) == (False, False)
    assert listed([*BEFORE, "Trip Plan.pdf", "trip plan.pdf"]) == (False, False)
    assert listed([*BEFORE, "Trip Plan.pdf", "c.txt"]) == (False, False)
    assert listed(["a.txt", "Trip Plan.pdf"]) == (False, False)


def test_a_forbidden_name_fails_even_when_it_was_there():
    assert listed([*BEFORE, "Trip Plan.pdf", "plan.pdf"], before=[*BEFORE, "plan.pdf"]) == (False, False)


def test_an_unlisted_folder_is_missing_evidence():
    assert listed(None) == (False, True)
    assert listed(BEFORE, before=None) == (False, True)
