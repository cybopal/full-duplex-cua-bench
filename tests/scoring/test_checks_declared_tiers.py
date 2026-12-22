"""Declared tiers of expected texts and the line-wise comparison built on them."""
from duplexcua.scoring.checks.declared_tiers import DeclaredTiers

TIERS = DeclaredTiers({"text_tiers": {"Garden Club": {"tier": "name"},
                                      "Buy two lamps.": {"tier": "text", "number_words": True},
                                      "Call the office.": {"tier": "text"}}})


def test_undeclared_text_is_exact_and_a_missing_table_declares_nothing():
    assert TIERS.tier("Garden Club") == "name" and TIERS.is_name("Garden Club")
    assert TIERS.tier("garden club") == "exact" and not TIERS.is_name("Call the office.")
    assert DeclaredTiers({}).tier("Garden Club") == "exact"


def test_lines_equal_verbatim_and_within_the_declared_tier():
    assert TIERS.lines_equal("Title\nCall the office", "Title\nCall the office.")
    assert TIERS.lines_equal("garden-club", "Garden Club")
    assert not TIERS.lines_equal("Title\nCall the office tomorrow.", "Title\nCall the office.")
    assert not TIERS.lines_equal("title", "Title")                       # undeclared lines are verbatim
    assert not TIERS.lines_equal("Title", "Title\nCall the office.")     # the line count is part of the text
    assert not TIERS.lines_equal(None, "Title") and not TIERS.lines_equal("Title", None)


def test_number_words_only_where_declared():
    assert TIERS.lines_equal("Buy 2 lamps.", "Buy two lamps.")
    plain = DeclaredTiers({"text_tiers": {"Buy two lamps.": {"tier": "text"}}})
    assert not plain.lines_equal("Buy 2 lamps.", "Buy two lamps.")


def test_a_line_that_stood_in_the_original_must_be_kept_verbatim():
    assert TIERS.lines_equal("Call the office", "Call the office.")
    assert not TIERS.lines_equal("Call the office", "Call the office.", original="Intro\nCall the office.")
    assert TIERS.lines_equal("Intro\nCall the office", "Intro\nCall the office.", original="Intro")
