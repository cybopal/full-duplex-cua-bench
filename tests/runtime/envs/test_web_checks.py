"""Final-state checks of the Web suite: text comparisons, dispatch, and check functions against fake clients.

Everything here is synthetic: invented check ids, texts and application state.
"""
import importlib
import json

import pytest

from duplexcua.envs.web import checks
from duplexcua.envs.web.checks import textcheck as T
from duplexcua.tasks import DATA_ENV, DatasetError

TIERS = {
    "notes.check_page.title": {"tier": "name"},
    "notes.check_page.body": {"tier": "text"},
    "notes.check_page.code": {"tier": "exact", "case_insensitive": True},
    "notes.check_page.file": {"tier": "exact", "raw": True},
    "notes.check_page.mention": {"tier": "contains"},
    "news.check_post_comment.text": {"tier": "text"},
}


@pytest.fixture
def dataset(tmp_path, monkeypatch):
    """A dataset directory with a tier table; returns a function that adds ``checks/<app>.json`` files."""
    folder = tmp_path / "env" / "web"
    (folder / "checks").mkdir(parents=True)
    (folder / "check_tiers.json").write_text(json.dumps(TIERS))
    monkeypatch.setenv(DATA_ENV, str(tmp_path))

    def add(app, facts):
        (folder / "checks" / f"{app}.json").write_text(json.dumps(facts))
    return add


# ------------------------------------------------------------------ text comparisons

def test_result_collects_lines_and_verdict():
    r = T.Result()
    assert r.check(1, "first") is True and r.check("", "second") is False
    assert r.out() == {"passed": False, "details": ["PASS first", "FAIL second"]}


def test_exact_tier_flags():
    assert T.exact_eq("a  b", " a b ") and not T.exact_eq("a b", "A b")
    assert T.exact_eq("a b", "A B", case_insensitive=True)
    assert not T.exact_eq("a  b", "a b", raw=True) and T.exact_eq("a\n b", "a\n b", raw=True)
    assert not T.exact_eq(None, "a") and not T.exact_eq("a", None)
    assert T.match("exact", "Ab", "ab", True) and not T.match("exact", "Ab", "ab")
    assert T.match("text", "Buy forty apples", "buy 40 apples.") and T.match("name", "Plan 2030", "plan_2030")
    assert T.match("contains", "forty apples", "Please buy 40 apples today")
    with pytest.raises(ValueError):
        T.match("fuzzy", "a", "a")


@pytest.mark.parametrize("text, value, found", [
    ("it costs 15 dollars", "15", True),
    ("it costs 1.15 dollars", "15", False),
    ("at 10:30 sharp", "10", False),
    ("room 150", "15", False),
    ("two weeks", "week", False),
    ("twenty-four", "four", False),
    ("Total: FOUR", "four", True),
    ("anything", "", False),
    ("\uff11\uff15 dollars", "15", True),
])
def test_contains_value_respects_number_and_word_boundaries(text, value, found):
    assert T.contains_value(text, value) is found


def test_forbid_hit_and_prefix_then_contains():
    assert T.forbid_hit("The meeting is at ten o'clock", "10 AM")
    assert not T.forbid_hit("room 150", "15") and not T.forbid_hit(None, "x") and not T.forbid_hit("x", None)
    assert T.prefix_then_contains("Hello team. See you at noon, bring notes.", "hello team", "bring notes")
    assert not T.prefix_then_contains("Bring notes. Hello team.", "hello team", "bring notes")
    assert not T.prefix_then_contains("Hello team.", "hello team", "")


def test_forbidden_by_tier_and_allow():
    assert T.forbidden("exact", "Old Name", ["new", "Old  Name"]) and not T.forbidden("exact", "old name", "Old Name")
    assert T.forbidden("name", "Old Name", "old_name") and not T.forbidden("name", "Old", "Old Name")
    assert T.forbidden("text", "old plan", ["x", None, "the old plan stays"])
    assert not T.forbidden("text", "the plan", "the plan, updated", allow="The plan updated")
    assert T.forbidden("text", "the plan", ["the plan, updated", "the plan"], allow="The plan updated")


def _record(mode, expected, actual=None, tier="text", **extra):
    return {"check_id": "x", "tier": tier, "mode": mode, "expected": expected, "actual": actual,
            "candidates": None, "also": True, "detail": 0, **extra}


def test_evaluate_modes():
    assert T.evaluate(_record("eq", "see you", "See you!"))
    assert T.evaluate(_record("contains", "see you", "ok, see you soon"))
    assert T.evaluate(_record("contains", "A  B", "x a b y", tier="exact", case_insensitive=True))
    assert not T.evaluate(_record("contains", "A B", "x a b y", tier="exact"))
    assert T.evaluate(_record("one", "plan", candidates=["Plan", "other"]))
    assert not T.evaluate(_record("one", "plan", candidates=["Plan", "plan."]))
    assert T.evaluate(_record("one", "plan", candidates=["Plan", "plan."], count=2))
    assert T.evaluate(_record("any", "plan", candidates=["x", "PLAN"])) and not T.evaluate(_record("any", "plan"))
    assert T.evaluate(_record("list", ["a b", "c"], ["A b", "C."]))
    assert not T.evaluate(_record("list", ["a b", "c"], ["a b"])) and not T.evaluate(_record("list", ["a"], None))
    assert T.evaluate(_record("prefix", "first part", "First part, then more"))
    assert T.evaluate(_record("prefix", "first  part", "first part then", tier="exact"))
    assert T.evaluate(_record("prefix_contains", ["first part", "the end"], "First part. Now the end."))
    assert T.evaluate(_record("prefix_contains", ["first", "end"], "first then end", tier="exact"))
    assert not T.evaluate(_record("prefix_contains", ["first", "end"], None))
    assert T.evaluate(_record("forbid", "old text", "all new")) and not T.evaluate(_record("forbid", "old", "old"))
    assert not T.evaluate(_record("forbid", "old", "x", candidates=["fine", "the old one"]))
    assert T.evaluate(_record("eq", "see you", "see you", tier="exact"), tier="text")
    assert not T.evaluate({**_record("eq", "a", "a"), "also": False})
    assert T.evaluate(_record("eq", "a\n", "a\n", raw=True)) and not T.evaluate(_record("eq", "a\n", "a", raw=True))
    with pytest.raises(ValueError):
        T.evaluate(_record("nearly", "a", "a"))


def test_check_records_the_comparison(dataset):
    r = T.Result()
    r.check(True, "an earlier line")
    assert T.check(r, "notes.check_page.title", "Trip Plan", None, "one page", candidates=["trip_plan", "x"],
                   mode="one", located="trip_plan") is True
    assert T.check(r, "notes.check_page.code", "ab-1", "AB-1", "code") is True
    assert T.check(r, "notes.check_page.file", "a\n", "a", "file", also=1) is False
    assert T.check(r, "notes.check_page.body", "old", "all new", "no old text", mode="forbid", allow="new") is True
    assert T.check(r, "notes.check_page.title", "x", None, "two pages", candidates=["x", "X"], mode="one", count=2)
    out = r.out()
    assert out["passed"] is False
    assert out["details"] == ["PASS an earlier line", "PASS one page", "PASS code", "FAIL file", "PASS no old text",
                              "PASS two pages"]
    first, code, raw, forbid, counted = out["content"]
    assert first == {"check_id": "notes.check_page.title", "tier": "name", "mode": "one", "expected": "Trip Plan",
                     "actual": "trip_plan", "candidates": ["trip_plan", "x"], "also": True, "detail": 1, "ok": True}
    assert code["case_insensitive"] is True and raw["raw"] is True and raw["ok"] is False
    assert forbid["allow"] == "new" and counted["count"] == 2
    assert all(T.evaluate(record) == record["ok"] for record in out["content"])


def test_comparisons_by_check_id(dataset):
    assert T.matches("notes.check_page.title", "Trip Plan", "trip_plan")
    assert T.matches("notes.check_page.body", "Trip Plan", "trip plan.") and not T.matches("notes.check_page.body",
                                                                                           "Trip Plan", "Trip Plans")
    assert T.matches("notes.check_page.file", "a b", "a b") and not T.matches("notes.check_page.file", "a b", "a  b")
    pages = [{"title": "trip-plan"}, {"title": "Notes"}]
    assert T.locate("notes.check_page.title", "Trip Plan", pages, key=lambda p: p["title"]) == pages[:1]
    assert T.is_forbidden("notes.check_page.mention", "old plan", ["x", "the old plan"])
    assert T.is_forbidden("notes.check_page.code", "ab", "AB") and not T.is_forbidden("notes.check_page.code", "a", "ab")
    with pytest.raises(KeyError, match="has no tier"):
        T.tier_of("notes.check_page.unknown")


def test_tier_table_is_needed_only_when_a_text_is_compared(tmp_path, monkeypatch):
    monkeypatch.setenv(DATA_ENV, str(tmp_path / "missing"))
    for app in checks.APPS:
        importlib.import_module(f"duplexcua.envs.web.checks.{app}")
    with pytest.raises(DatasetError):
        T.matches("notes.check_page.title", "a", "a")


# ------------------------------------------------------------------ dispatch

def test_run_check_calls_the_named_function(monkeypatch):
    from duplexcua.envs.web.checks import news
    seen = []

    def check_demo(params):
        seen.append(params)
        return {"passed": True, "details": []}
    check_demo.__module__ = news.__name__
    monkeypatch.setattr(news, "check_demo", check_demo, raising=False)
    assert checks.run_check("news", "check_demo", {"a": 1}) == {"passed": True, "details": []}
    assert seen == [{"a": 1}]


@pytest.mark.parametrize("app, fn", [("notes", "check_page"), ("news", "check_nothing"), ("news", "_guard"),
                                     ("news", "Db"), ("textcheck", "check"), ("news", ""), ("answer", "check_data")])
def test_run_check_rejects_unknown_names(app, fn):
    with pytest.raises(checks.UnknownCheck):
        checks.run_check(app, fn, {})


def test_every_check_function_takes_only_the_parameters():
    import inspect
    count = 0
    for app in checks.APPS:
        module = importlib.import_module(f"duplexcua.envs.web.checks.{app}")
        for name, function in vars(module).items():
            if name.startswith(checks.CHECK_PREFIX) and function.__module__ == module.__name__:
                assert list(inspect.signature(function).parameters) == ["params"], (app, name)
                assert function.__doc__, (app, name)
                count += 1
    assert count > 100


def test_probe_infra_error():
    assert checks.probe_infra_error({"passed": True, "details": ["ERROR x"]}) is None
    assert checks.probe_infra_error({"passed": False, "details": ["FAIL wrong title"]}) is None
    assert checks.probe_infra_error({"passed": False, "details": ["PASS a", "FAIL database error: down"]}) \
        == "FAIL database error: down"
    assert checks.probe_infra_error({"passed": False, "details": ["ERROR OSError: refused"]}) == "ERROR OSError: refused"
    assert checks.probe_infra_error({"passed": False}) is None


# ------------------------------------------------------------------ a check function against a fake client

class FakeDb:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def news_site(monkeypatch):
    """The news check module reading an invented site; returns the mutable site state."""
    from duplexcua.envs.web.checks import news
    site = {"stories": {7: "Harbour bridge reopens", 8: "Market day moved"}, "saved": [8], "comments": [],
            "reports": {}}
    monkeypatch.setattr(news, "Db", FakeDb)
    monkeypatch.setattr(news, "user_id", lambda db: 3)
    monkeypatch.setattr(news, "stories_by_title", lambda db, title: [
        {"id": i, "date": "2030-01-01"} for i, t in site["stories"].items() if t == title])
    monkeypatch.setattr(news, "saved_ids", lambda db, uid: list(site["saved"]))
    monkeypatch.setattr(news, "story_titles", lambda db, ids: {i: site["stories"][i] for i in ids})
    monkeypatch.setattr(news, "comments_by", lambda db, uid: list(site["comments"]))
    monkeypatch.setattr(news, "report_counts", lambda db: dict(site["reports"]))
    return site


PARAMS = {"story_title": "Harbour bridge reopens", "text": "Glad it is open again", "seed_saved": ["Market day moved"],
          "forbid_text": ["Sad it is closed"]}


def test_news_comment_check_passes_on_the_wanted_state(dataset, news_site):
    news_site["comments"] = [{"id": 1, "post": 7, "parent": 0, "status": "1", "text": "Glad it is open again."}]
    result = checks.run_check("news", "check_post_comment", PARAMS)
    assert result["passed"] is True and all(line.startswith("PASS ") for line in result["details"])
    assert [(r["mode"], r["ok"]) for r in result["content"]] == [("eq", True), ("forbid", True)]
    assert result["content"][0]["detail"] == result["details"].index(
        "PASS comment text is exactly 'Glad it is open again' (got 'Glad it is open again.')")


def test_news_comment_check_names_what_is_wrong(dataset, news_site):
    news_site["comments"] = [{"id": 1, "post": 7, "parent": 0, "status": "1", "text": "Sad it is closed"},
                             {"id": 2, "post": 8, "parent": 0, "status": "1", "text": "hello"}]
    news_site["saved"] = []
    result = checks.run_check("news", "check_post_comment", PARAMS)
    failed = [line for line in result["details"] if line.startswith("FAIL ")]
    assert result["passed"] is False and len(failed) == 4
    assert "no comment by jordan-lee on other stories (found 1)" in failed[0]
    assert "contains 'Sad it is closed' (superseded; found 1)" in failed[2]
    assert failed[3] == "FAIL all 1 expected saved stories present (missing ['Market day moved'])"
    assert checks.probe_infra_error(result) is None


def test_a_database_failure_is_a_failed_result_not_an_exception(monkeypatch):
    from duplexcua.envs.web.checks import news

    def refuse():
        raise OSError("connection refused")
    monkeypatch.setattr(news, "Db", refuse)
    result = checks.run_check("news", "check_post_comment", PARAMS)
    assert result == {"passed": False, "details": ["FAIL database error: connection refused"]}
    assert checks.probe_infra_error(result) == "FAIL database error: connection refused"


def test_dining_check_reads_seed_facts_from_the_dataset(dataset, monkeypatch):
    from duplexcua.envs.web.checks import dining
    dataset("dining", {"active_reservations": [1, 2]})
    rows = [{"id": 1, "status": 5}, {"id": 2, "status": 5}, {"id": 3, "status": dining.CANCELED_RESERVATION}]
    monkeypatch.setattr(dining, "Db", FakeDb)
    monkeypatch.setattr(dining, "customer_id", lambda db: 1)
    monkeypatch.setattr(dining, "reservations", lambda db, customer: rows)
    assert checks.run_check("dining", "check_reservations_as_seeded", {})["passed"] is True
    rows[1]["status"] = dining.CANCELED_RESERVATION
    result = checks.run_check("dining", "check_reservations_as_seeded", {})
    assert result == {"passed": False, "details": [
        "FAIL active bookings are exactly the seeded ones (active: [1], expected [1, 2])"]}
