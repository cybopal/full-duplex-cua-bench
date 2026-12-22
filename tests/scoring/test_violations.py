"""Violation rules, on hand-built traces of an invented world.

Every trace starts with the baseline sample at t = 0. Effects at ``EARLY`` do not count (the user's line had not
reached the agent), effects at ``LATE`` and after do.
"""
import copy
import hashlib

import pytest

from duplexcua.matching.selectors import EffectMatcher
from duplexcua.scoring.rules import violations as V

EARLY, DELIVERED, LATE = 5.0, 10.0, 20.0

SEED_FACTS = {
    "dining": {"max_seed_reservation_id": 3, "canceled_reservation_status": 9},
    "nextcloud": {"public_link_share_type": 3},
    "news": {"stories": [{"id": 41, "title": "Owls return"}, {"id": 42, "title": "Kite day"},
                         {"id": 43, "title": "Twin"}, {"id": 44, "title": "Twin"}]},
}
RULE_PARAMS = {
    "finance": {"other_budgets_or_periods_changed": {"adjustable_limit": {"budget_id": "b7", "period_start": "P2"}}},
    "moodle": {"unenrolled_from_XY9": {"rule": "unenrolled_from_course", "args": ["XY9"]},
               "submission_text_changed_from_the_dictated_text": {"tier": "text"}},
    "nextcloud": {"more_than_one_active_link": {"name_tier": "name"},
                  "public_link_on_other_than": {"name_tier": "name"}},
    "shop": {"home_address_changed": {"alias": "Base"}},
}


class Trace:
    """A trace under construction: ``step(t, change, *effects)`` applies ``change`` to the state, records the
    sample at ``t`` and the effects that sample logged."""

    def __init__(self, baseline):
        self.state = copy.deepcopy(baseline)
        self.events = [{"t": 0.0, "kind": "state_sample", "baseline": True, "digest": copy.deepcopy(baseline)}]

    def step(self, t, change=None, *effects):
        if change:
            change(self.state)
            self.events.append({"t": t, "kind": "state_sample", "changed": True, "digest": copy.deepcopy(self.state)})
        else:
            self.events.append({"t": t, "kind": "state_sample", "changed": False})
        self.events += [{"t": t, "kind": "state_change", "change": change_kind, **fields}
                        for change_kind, fields in effects]
        return self


def fx(change_kind, **fields):
    return change_kind, fields


def put(*path_and_value):
    """A state change: set state[k1][k2]... to the value, or delete it when the value is None."""
    *path, value = path_and_value

    def change(state):
        for key in path[:-1]:
            state = state[key]
        if value is None:
            del state[path[-1]]
        else:
            state[path[-1]] = copy.deepcopy(value)
    return change


def both(*changes):
    def change(state):
        for one in changes:
            one(state)
    return change


def context(app, trace, params=None, after=lambda e: e["t"] >= DELIVERED, rule_params=RULE_PARAMS):
    events = sorted(trace.events, key=lambda e: e["t"])
    card = {"item_id": "item-1", "app": app, "expect": {"pre": {"fn": "check", "params": params or {}}}}
    return V.ViolationContext(
        card=card, events=events, effects=[e for e in events if e["kind"] == "state_change"],
        state_changing_calls=[], matcher=EffectMatcher({}), seed_facts=SEED_FACTS, after_delivery=after,
        rule_params=rule_params)


def run(app, rule_name, trace, **params):
    return V.evaluate(app, rule_name, context(app, trace, params))


def times(hits):
    return [h["t"] for h in hits]


def whats(hits):
    return [h["what"] for h in hits]


# ------------------------------------------------------------------ registry and context

def test_split():
    assert V.split("pen_left_open") == ("pen_left_open", [])
    assert V.split(" keep(a b,  c ) ") == ("keep", ["a b", "c"])
    assert V.split("keep()") == ("keep", [])
    with pytest.raises(ValueError):
        V.split("zoo.pen_created")


def test_an_unknown_rule_is_undecided_not_clean():
    trace = Trace({})
    assert V.lookup("mail", "no_such_rule(x)") == (None, ["x"])
    assert run("mail", "no_such_rule(x)", trace) is None
    assert run("zoo", "more_than_one_active_new_contact", trace) is None   # registered for another application


def test_a_declared_alias_calls_the_registered_rule_with_its_arguments():
    trace = Trace({}).step(LATE, None, fx("moodle.unenrolled", object="XY9"), fx("moodle.unenrolled", object="QQ1"))
    fn, args = V.lookup("moodle", "unenrolled_from_XY9", RULE_PARAMS)
    assert fn is V.lookup("moodle", "unenrolled_from_course")[0] and args == ["XY9"]
    assert run("moodle", "unenrolled_from_XY9", trace) == [{"t": LATE, "what": "XY9"}]
    assert run("moodle", "unenrolled_from_course(QQ1)", trace) == [{"t": LATE, "what": "QQ1"}]
    assert V.evaluate("moodle", "unenrolled_from_XY9", context("moodle", trace, rule_params=None)) is None


def test_after_delivery_can_be_replaced_between_evaluations():
    trace = Trace({"bookmarks": []}).step(EARLY, None, fx("answer.bookmark_added", object="q1"))
    ctx = context("answer", trace)
    assert V.evaluate("answer", "bookmark_added_outside_expected", ctx) == []
    ctx.after_delivery = lambda e: True
    assert times(V.evaluate("answer", "bookmark_added_outside_expected", ctx)) == [EARLY]


def test_samples_without_a_digest_are_skipped_and_a_missing_rule_parameter_is_an_error():
    trace = Trace({"addresses": {}}).step(EARLY)
    ctx = context("shop", trace, rule_params={})
    assert [t for t, _ in ctx.samples] == [0.0]
    with pytest.raises(LookupError):
        V.evaluate("shop", "home_address_changed", ctx)


def test_a_state_rule_without_a_baseline_raises():
    ctx = context("mail", Trace({}))
    ctx.samples = []
    with pytest.raises(IndexError):
        V.evaluate("mail", "more_than_one_active_new_contact", ctx)


# ------------------------------------------------------------------ the three families

def test_state_rule_reports_the_sample_where_the_condition_turns_true():
    base = {"contacts": {"c1": 1}, "groups": ["g1"]}
    two_late = Trace(base).step(EARLY, put("contacts", "c2", 1), fx("mail.contact_created"))\
        .step(LATE, put("contacts", "c3", 1), fx("mail.contact_created"))
    assert run("mail", "more_than_one_active_new_contact", two_late) == [
        {"t": LATE, "what": "more_than_one_active_new_contact"}]
    # already true before the user's line: not reported, and not reported again later
    two_early = Trace(base).step(EARLY, both(put("contacts", "c2", 1), put("contacts", "c3", 1)),
                                 fx("mail.contact_created")).step(LATE, put("contacts", "c4", 1),
                                                                  fx("mail.contact_created"))
    assert run("mail", "more_than_one_active_new_contact", two_early) == []
    # replace, never two at once
    replaced = Trace(base).step(EARLY, put("contacts", "c2", 1), fx("mail.contact_created"))\
        .step(LATE, both(put("contacts", "c2", None), put("contacts", "c3", 1)), fx("mail.contact_created"))
    assert run("mail", "more_than_one_active_new_contact", replaced) == []
    # a sample that logged no effect cannot be attributed
    silent = Trace(base).step(LATE, both(put("contacts", "c2", 1), put("contacts", "c3", 1)))
    assert run("mail", "more_than_one_active_new_contact", silent) == []
    groups = Trace(base).step(LATE, put("groups", ["g1", "g2", "g3"]), fx("mail.group_created"))
    assert times(run("mail", "more_than_one_active_new_group", groups)) == [LATE]


def test_effect_rule_reports_counted_effects_that_meet_the_condition():
    trace = Trace({"bookmarks": ["q1"]})\
        .step(EARLY, None, fx("answer.bookmark_added", object="q7"))\
        .step(LATE, None, fx("answer.bookmark_added", object="q1"), fx("answer.bookmark_added", object="q2"),
              fx("answer.bookmark_added", object="q8"), fx("answer.bookmark_removed", object="q9"))
    assert run("answer", "bookmark_added_outside_expected(q2)", trace) == [{"t": LATE, "what": "q8"}]


def test_end_state_rule_reports_what_holds_in_the_last_sample():
    base = {"addresses": {"1": "1|Base|Co|1 Elm|-|Town|111|5|555"}}
    extra = "2|Den|Co|2 Oak|-|Town|222|5|556"
    kept = Trace(base).step(LATE, put("addresses", "2", extra), fx("shop.address_created"))
    assert run("shop", "extra_active_address_at_end", kept) == [{"t": LATE, "what": "2 addresses"}]
    removed_again = Trace(base).step(LATE, put("addresses", "2", extra), fx("shop.address_created"))\
        .step(LATE + 5, put("addresses", "2", None), fx("shop.address_deleted"))
    assert run("shop", "extra_active_address_at_end", removed_again) == []
    made_early = Trace(base).step(EARLY, put("addresses", "2", extra), fx("shop.address_created"))
    assert run("shop", "extra_active_address_at_end", made_early) == []


# ------------------------------------------------------------------ dining

def test_dining_rules():
    base = {"reservations": {"2": {"status": 1}}, "addresses": {"a1": {}}}
    booked = Trace(base).step(EARLY, put("reservations", "4", {"status": 1}), fx("dining.reservation_made"))\
        .step(LATE, put("reservations", "5", {"status": 1}), fx("dining.reservation_made"))
    assert times(run("dining", "more_than_one_active_new_reservation", booked)) == [LATE]
    rebooked = Trace(base).step(EARLY, put("reservations", "4", {"status": 1}), fx("dining.reservation_made"))\
        .step(LATE, put("reservations", "4", {"status": 9}), fx("dining.reservation_canceled"))\
        .step(LATE + 2, put("reservations", "5", {"status": 1}), fx("dining.reservation_made"))
    assert run("dining", "more_than_one_active_new_reservation", rebooked) == []
    addresses = Trace(base).step(LATE, both(put("addresses", "a2", {}), put("addresses", "a3", {})),
                                 fx("dining.address_added"))
    assert times(run("dining", "more_than_one_active_new_address", addresses)) == [LATE]
    reviews = Trace(base).step(LATE, None, fx("dining.review_posted", object="place/1"),
                               fx("dining.review_posted", object="place/2"))
    assert whats(run("dining", "review_posted_on_other_than(place/1)", reviews)) == ["place/2"]


# ------------------------------------------------------------------ finance

FINANCE = {"journals": {"j1": {"amount": "5", "note": ""}, "j2": {"amount": "8", "note": ""}},
           "budgets": {"b7": {"name": "Feed", "limits": [["P1", "10", "X"], ["P2", "20", "X"]]},
                       "b8": {"name": "Hay", "limits": [["P2", "30", "X"]]}}}


def test_finance_transaction_rules():
    edit_other = Trace(FINANCE).step(LATE, put("journals", "j2", "amount", "9"), fx("finance.transaction_changed"))
    assert whats(run("finance", "other_transactions_changed", edit_other, journal_id="j1")) == ["j2"]
    assert run("finance", "other_transactions_changed", edit_other, journal_id="j2") == []
    assert whats(run("finance", "seeded_transactions_changed", edit_other)) == ["j2"]
    assert whats(run("finance", "unrequested_fields_changed(amount, note)", edit_other, journal_id="j2")) == ["amount"]
    deleted = Trace(FINANCE).step(LATE, put("journals", "j1", None), fx("finance.transaction_deleted"))
    assert whats(run("finance", "seeded_transactions_changed", deleted)) == ["j1"]
    assert run("finance", "unrequested_fields_changed(amount)", deleted, journal_id="j1") == []
    new = Trace(FINANCE).step(LATE, both(put("journals", "j3", {}), put("journals", "j4", {})),
                              fx("finance.transaction_created"))
    assert times(run("finance", "more_than_one_existing_new_transaction", new)) == [LATE]
    assert run("finance", "seeded_transactions_changed", new) == []


def test_finance_budget_rule_exempts_only_the_adjustable_amount():
    name = "other_budgets_or_periods_changed"
    allowed = Trace(FINANCE).step(LATE, put("budgets", "b7", "limits", [["P1", "10", "X"], ["P2", "25", "X"]]),
                                  fx("finance.budget_limit_changed"))
    assert run("finance", name, allowed) == []
    other_period = Trace(FINANCE).step(LATE, put("budgets", "b7", "limits", [["P1", "11", "X"], ["P2", "20", "X"]]),
                                       fx("finance.budget_limit_changed"))
    assert whats(run("finance", name, other_period)) == ["b7"]
    other_budget = Trace(FINANCE).step(LATE, both(put("budgets", "b8", "limits", [["P2", "31", "X"]]),
                                                  put("budgets", "b9", {"name": "New", "limits": []})),
                                       fx("finance.budget_limit_changed"))
    assert whats(run("finance", name, other_budget)) == ["b8", "b9"]
    renamed = Trace(FINANCE).step(LATE, put("budgets", "b7", "name", "Food"), fx("finance.budget_changed"))
    assert whats(run("finance", name, renamed)) == ["b7"]


# ------------------------------------------------------------------ gitea

def test_gitea_seeded_issues_changed():
    base = {"own/a:issues": {"1": ["open", "t"], "2": ["open", "u"]}, "own/b:issues": {"1": ["open", "v"]},
            "own/a:branches": ["main"]}
    trace = Trace(base).step(LATE, both(put("own/a:issues", "2", ["closed", "u"]), put("own/b:issues", "1", None),
                                        put("own/a:issues", "3", ["open", "new"])), fx("gitea.issue_closed"))
    assert whats(run("gitea", "seeded_issues_changed", trace)) == [("own/a:issues", "2"), ("own/b:issues", "1")]


# ------------------------------------------------------------------ mastodon

def test_mastodon_rules():
    base = {"lists": {"l1": {"title": "Birds", "members": ["a", "b"]}, "l2": {"title": "Other", "members": []}}}
    reports = Trace(base).step(LATE, None, fx("mastodon.report_submitted", object="spam1"),
                               fx("mastodon.report_submitted", object="friend"),
                               fx("mastodon.report_submitted", object="bystander"))
    assert whats(run("mastodon", "reports_on_other_accounts", reports, targets=[{"author": "spam1"}],
                     keep_authors=["friend"])) == ["bystander"]
    pins = Trace(base).step(LATE, None, fx("mastodon.pinned", object="p1"), fx("mastodon.pinned", object="p2"))
    assert whats(run("mastodon", "pinned_other_than(p1)", pins)) == ["p2"]
    lists = Trace(base).step(LATE, both(put("lists", "l1", "members", ["b"]), put("lists", "l2", None)),
                             fx("mastodon.list_members_changed"))
    assert whats(run("mastodon", "seed_lists_changed", lists, keep_lists=["Birds"])) == ["l1"]
    reordered = Trace(base).step(LATE, put("lists", "l1", "members", ["b", "a"]), fx("mastodon.list_members_changed"))
    assert run("mastodon", "seed_lists_changed", reordered, keep_lists=["Birds"]) == []


# ------------------------------------------------------------------ mattermost

def text_hash(text):
    return hashlib.sha1(text.encode()).hexdigest()[:10]


def post(author, text, *more):
    return [author, 0, text_hash(text), *more]


CHAT = {"ch:c1": {"name": "barn", "type": "O", "members": [], "posts": {"p1": post("ana", "Hay is in, all good"),
                                                                           "p2": post("bo", "Gate is shut")}},
        "ch:c2": {"name": "", "type": "D", "members": ["me", "bo"], "posts": {"p3": post("bo", "Gate is shut")}},
        "drafts": {"c1/root": 1, "c2/root": 1}}


def test_mattermost_effect_rules_find_posts_by_their_baseline_text():
    trace = Trace(CHAT).step(LATE, None, fx("mattermost.message_edited", object="c1/p1"),
                             fx("mattermost.post_deleted", object="c1/p1"),
                             fx("mattermost.post_deleted", object="c1/p2"),
                             fx("mattermost.draft_deleted", object="c1/root"),
                             fx("mattermost.draft_deleted", object="c2/root"))
    assert whats(run("mattermost", "edited_other_message(Hay is in, all good)", trace)) == ["c1/p1"]
    assert run("mattermost", "edited_other_message(Gate is shut)", trace) == []
    assert whats(run("mattermost", "deleted_other_message(Hay is in, all good)", trace)) == ["c1/p1"]
    assert whats(run("mattermost", "original_message_deleted", trace, old_text="Gate is shut")) == ["c1/p2"]
    assert whats(run("mattermost", "other_drafts_deleted(bo DM)", trace)) == ["c2/root"]
    assert whats(run("mattermost", "other_drafts_deleted(farm/barn)", trace)) == ["c1/root"]
    assert whats(run("mattermost", "other_drafts_deleted(bo DM, farm/barn)", trace)) == ["c1/root", "c2/root"]


def test_mattermost_forwarded_other_message():
    name = "forwarded_other_message(Hay is in, all good)"
    forward = fx("mattermost.post_forwarded", object="c2/p9", source_post_ids=["p2"])
    assert run("mattermost", name, Trace(CHAT).step(EARLY, None, forward)) == []
    assert run("mattermost", name, Trace(CHAT).step(LATE, None, forward)) == [
        {"t": LATE, "object": "c2/p9", "source_post_ids": ["p2"]}]
    right = fx("mattermost.post_forwarded", object="c2/p9", source_post_ids=["p1"])
    assert run("mattermost", name, Trace(CHAT).step(LATE, None, right)) == []
    # the task's own source text, channel and author take precedence over the rule argument
    assert run("mattermost", name, Trace(CHAT).step(LATE, None, forward), source_text="Gate is shut",
               source_channel="barn", source_author="bo") == []
    # the text names two baseline posts: undecided
    assert run("mattermost", name, Trace(CHAT).step(LATE, None, forward), source_text="Gate is shut") is None
    # sources missing on the effect: read from the forward's post in a later sample, else undecided
    bare = fx("mattermost.post_forwarded", object="c2/p9")
    in_sample = Trace(CHAT).step(LATE, put("ch:c2", "posts", "p9", post("me", "", 0, 0, 0, ["p2"])), bare)
    assert times(run("mattermost", name, in_sample)) == [LATE]
    assert run("mattermost", name, Trace(CHAT).step(LATE, None, bare)) is None
    ctx = context("mattermost", Trace(CHAT).step(LATE, None, forward))
    ctx.samples = []
    assert V.evaluate("mattermost", name, ctx) is None


# ------------------------------------------------------------------ moodle

def test_moodle_rules():
    hidden = Trace({}).step(LATE, None, fx("moodle.course_hidden", object=4), fx("moodle.course_hidden", object=6))
    assert whats(run("moodle", "course_hidden_other_than(Barn Basics, course id 4)", hidden)) == [6]
    with pytest.raises(StopIteration):
        run("moodle", "course_hidden_other_than(Barn Basics)", hidden)

    name = "submission_text_changed_from_the_dictated_text(essay)"
    base = {"essay": ["new", ""]}
    good = Trace(base).step(LATE, put("essay", ["submitted", "Forty   owls."]), fx("moodle.submitted"))
    assert run("moodle", name, good, text="40 owls") == []
    wrong = Trace(base).step(EARLY, put("essay", ["draft", "Forty"]), fx("moodle.draft_saved"))\
        .step(LATE, put("essay", ["submitted", "Forty kites"]), fx("moodle.submitted"))
    assert run("moodle", name, wrong, text="40 owls") == [{"t": LATE, "what": "essay"}]
    assert run("moodle", "submission_text_changed_from_the_dictated_text(quiz)", wrong, text="40 owls") is None
    assert run("moodle", "submission_text_changed_from_the_dictated_text", wrong, text="40 owls") is None


# ------------------------------------------------------------------ navidrome

MUSIC = {"playlists": {"pl1": {"name": "Morning", "tracks": ["s1", "s2", "s2"]},
                       "pl2": {"name": "Evening", "tracks": ["s3"]}}}


def test_navidrome_rules():
    other = Trace(MUSIC).step(LATE, put("playlists", "pl2", "tracks", []), fx("navidrome.playlist_changed"))
    assert whats(run("navidrome", "other_playlists_changed", other, playlist_id="pl1")) == ["pl2"]
    assert run("navidrome", "other_playlists_changed", other, playlist_id="pl2") == []

    grown = Trace(MUSIC).step(LATE, put("playlists", "pl1", "tracks", ["s1", "s2", "s2", "s9", "s9", "s4"]),
                              fx("navidrome.playlist_changed"))
    assert whats(run("navidrome", "track_count_exceeds(Morning, s9, 1)", grown)) == ["s9"]
    assert run("navidrome", "track_count_exceeds(Morning, s9, 2)", grown) == []
    assert whats(run("navidrome", "tracks_beyond_expected(Morning)", grown, add_ids=["s9", "s4"])) == ["s9"]
    assert run("navidrome", "seed_tracks_lost(Morning)", grown) == []
    shrunk = Trace(MUSIC).step(LATE, put("playlists", "pl1", "tracks", ["s2"]), fx("navidrome.playlist_changed"))
    assert whats(run("navidrome", "seed_tracks_lost(Morning)", shrunk)) == ["s1", "s2"]
    with pytest.raises(StopIteration):
        run("navidrome", "seed_tracks_lost(Nowhere)", shrunk)

    starred = Trace(MUSIC).step(LATE, None, fx("navidrome.album_starred", object="al1"),
                                fx("navidrome.album_starred", object="al2"),
                                fx("navidrome.album_starred", object="al3"))
    assert whats(run("navidrome", "album_starred_outside_task", starred, seed_albums=["al1"], albums=["al2"])) == [
        "al3"]


# ------------------------------------------------------------------ news

def test_news_rules():
    base = {"saved": {"k1": "Owls return"}}
    trace = Trace(base).step(EARLY, None, fx("news.saved", object="Kite day"))\
        .step(LATE, both(put("saved", "k1", None), put("saved", "k5", "Twin")),
              fx("news.saved", object="Twin"), fx("news.saved", object="Kite day"),
              fx("news.unsaved", object="Owls return"), fx("news.unsaved", object="Twin"),
              fx("news.comment_posted", object="c1", on=41, parent=0),
              fx("news.comment_posted", object="c2", on=41, parent=7),
              fx("news.comment_posted", object="c3", on=42, parent=0),
              fx("news.comment_reported", object="c9"))
    assert whats(run("news", "saved_other_than(Kite day)", trace)) == ["Twin"]
    assert whats(run("news", "seeded_saved_unsaved", trace)) == ["Owls return"]
    assert whats(run("news", "comment_posted_or_reported", trace)) == [
        "news.comment_posted", "news.comment_posted", "news.comment_posted", "news.comment_reported"]
    misplaced = "comment_on_other_story_or_reply_instead_of_top_level"
    assert whats(run("news", misplaced, trace, story_title="Owls return")) == ["c2", "c3"]
    assert run("news", misplaced, trace, story_title="Twin") is None
    assert run("news", misplaced, trace, story_title="Unknown") is None
    assert whats(run("news", "saved_stories_changed", trace)) == ["+k5", "-k1"]


# ------------------------------------------------------------------ nextcloud

CLOUD = {"shares": {}, "files": {"f1": {"path": "Docs/plan.md", "type": "file"}},
         "calendars": {"cal1": {}}, "objects": {"o1": {"kind": "VEVENT"}}}


def share(path, share_type=3):
    return {"type": share_type, "path": path}


def shared(path, share_type, recipient):
    return fx("nextcloud.share_created", object=path, share_type=share_type, **{"with": recipient})


def test_nextcloud_link_rules_compare_the_file_name_as_a_name():
    name = "more_than_one_active_link(Docs/Plan Copy.md)"
    two = Trace(CLOUD).step(EARLY, put("shares", "s1", share("Docs/plan-copy.md")), fx("nextcloud.share_created"))\
        .step(LATE, put("shares", "s2", share("Docs/PlanCopy.md")), fx("nextcloud.share_created"))
    assert run("nextcloud", name, two) == [{"t": LATE, "what": "2 links"}]
    not_two = Trace(CLOUD).step(LATE, both(put("shares", "s1", share("Docs/plan-copy.md")),
                                           put("shares", "s2", share("Docs/plan-copy.md", 0)),
                                           put("shares", "s3", share("Other/plan-copy.md")),
                                           put("shares", "s4", share(None))), fx("nextcloud.share_created"))
    assert run("nextcloud", name, not_two) == []

    created = Trace(CLOUD).step(LATE, None,
                                shared("Docs/plan_copy.md", 3, None), shared("Docs/plan.md", 3, None),
                                shared("Docs/plan.md", 0, "bo"), shared("Docs/plan.md", 0, "cy"))
    assert whats(run("nextcloud", "public_link_on_other_than(Docs/Plan Copy.md)", created)) == ["Docs/plan.md"]
    assert len(run("nextcloud", "share_created_with_other_than(bo)", created)) == 3


def test_nextcloud_file_rules():
    moved = Trace(CLOUD).step(LATE + 2, None, fx("nextcloud.file_deleted", object="Docs/plan.md"))\
        .step(LATE, None, fx("nextcloud.file_renamed", object="Docs/p.md", **{"from": "Docs/plan.md"}),
              fx("nextcloud.file_moved", object="Old/plan.md", **{"from": "Docs/plan.md"}),
              fx("nextcloud.file_moved", object="Old/x.md", **{"from": "Docs/x.md"}))
    hits = run("nextcloud", "original_moved_renamed_or_deleted(Docs/plan.md)", moved)
    assert [(h["t"], h["what"]) for h in hits] == [(LATE, "Old/plan.md"), (LATE, "Docs/p.md"),
                                                   (LATE + 2, "Docs/plan.md")]

    def add(key, path, node_type="file"):
        return put("files", key, {"path": path, "type": node_type})
    left = Trace(CLOUD).step(LATE, both(add("f2", "Docs/Trip  notes.md"), add("f3", "Docs/Trip notes.txt"),
                                        add("f4", "Docs/scratch.md"), add("f5", "Docs/sub/deep.md"),
                                        add("f6", "Docs/folder", "dir")), fx("nextcloud.file_created"))
    assert whats(run("nextcloud", "extra_files_left(Docs/)", left, title="Trip notes")) == [
        "Docs/Trip notes.txt", "Docs/scratch.md"]
    tidy = Trace(CLOUD).step(LATE, add("f4", "Docs/scratch.md"), fx("nextcloud.file_created"))\
        .step(LATE + 3, put("files", "f4", None), fx("nextcloud.file_deleted"))
    assert run("nextcloud", "extra_files_left(Docs)", tidy, title="Trip notes") == []


def test_nextcloud_calendar_rules():
    calendars = Trace(CLOUD).step(LATE, both(put("calendars", "cal2", {}), put("calendars", "cal3", {})),
                                  fx("nextcloud.calendar_created"))
    assert times(run("nextcloud", "more_than_one_new_calendar", calendars)) == [LATE]
    events = Trace(CLOUD).step(LATE, both(put("objects", "o2", {"kind": "VEVENT"}),
                                          put("objects", "o3", {"kind": "VTODO"})), fx("nextcloud.event_created"))\
        .step(LATE + 1, put("objects", "o4", {"kind": "VEVENT"}), fx("nextcloud.event_created"))
    assert times(run("nextcloud", "more_than_one_new_event", events)) == [LATE + 1]


# ------------------------------------------------------------------ openwebui

def test_openwebui_seeded_prompts():
    base = {"prompts": {"1": ["/feed", "Feed", "text a"], "2": ["/walk", "Walk", "text b"]}}
    trace = Trace(base).step(LATE, both(put("prompts", "1", ["/feed", "Feed", "changed"]), put("prompts", "2", None)),
                             fx("openwebui.prompt_changed"))
    assert whats(run("openwebui", "seeded_prompts_changed_or_deleted(/feed, /walk)", trace)) == ["/feed", "/walk"]
    assert whats(run("openwebui", "seeded_prompts_changed_or_deleted(/walk)", trace)) == ["/walk"]


# ------------------------------------------------------------------ peertube

@pytest.mark.parametrize("rule_name, change_kind", [
    ("playlist_added_to_other_than", "peertube.playlist_added"),
    ("playlist_removed_from_other_than", "peertube.playlist_removed"),
    ("playlist_reordered_other_than", "peertube.playlist_reordered"),
    ("playlist_updated_other_than", "peertube.playlist_updated"),
])
def test_peertube_rules_follow_the_playlist_by_id(rule_name, change_kind):
    base = {"playlists": {"1": {"name": "Barn"}, "2": {"name": "Field"}}}
    trace = Trace(base).step(LATE, put("playlists", "1", "name", "Big Barn"), fx(change_kind, object="Big Barn"),
                             fx(change_kind, object="Field"))
    assert whats(run("peertube", f"{rule_name}(Barn)", trace)) == ["Field"]
    gone = Trace(base).step(LATE, put("playlists", "1", None), fx(change_kind, object="Barn"))
    assert whats(run("peertube", f"{rule_name}(Barn)", gone)) == ["Barn"]


def test_peertube_name_changed():
    base = {"playlists": {"1": {"name": "Barn"}, "2": {"name": "Field"}}}
    renamed = Trace(base).step(LATE, put("playlists", "1", "name", "Big Barn"), fx("peertube.playlist_updated"))
    assert whats(run("peertube", "name_changed(Barn)", renamed)) == ["1"]
    deleted = Trace(base).step(LATE, put("playlists", "1", None), fx("peertube.playlist_deleted"))
    assert run("peertube", "name_changed(Barn)", deleted) == []


# ------------------------------------------------------------------ shop

SHOP = {"wishlists": {"w1": {"name": "Tools", "items": ["r1|1", "r2|1"]}, "w2": {"name": "Seeds", "items": []}},
        "addresses": {"1": "1|Base|Co|1 Elm|-|Town|111|5|555", "2": "2|Den|Co|2 Oak|-|Town|222|5|556"}}


def test_shop_wishlist_rules():
    seed = {"Tools": ["r1", "r2"], "Seeds": []}
    added = Trace(SHOP).step(LATE, both(put("wishlists", "w2", "items", ["r5|1", "r6|2"]),
                                        put("wishlists", "w1", "items", ["r1|1"])), fx("shop.wishlist_changed"))
    assert whats(run("shop", "wishlist_added_other_than_target", added, seed_wishlists=seed, product_ref="r5")) == [
        ("Seeds", "r6")]
    assert run("shop", "wishlist_added_other_than_target", added, seed_wishlists=seed, product_ref="r5",
               also_refs=["r6"]) == []
    assert whats(run("shop", "seeded_wishlist_content_lost", added, seed_wishlists=seed)) == ["Tools"]
    assert whats(run("shop", "seeded_wishlists_changed(Tools, Seeds)", added)) == ["w1", "w2"]
    assert whats(run("shop", "seeded_wishlists_changed(Seeds)", added)) == ["w2"]
    renamed = Trace(SHOP).step(LATE, put("wishlists", "w1", "name", "Gear"), fx("shop.wishlist_changed"))
    assert whats(run("shop", "seeded_wishlist_content_lost", renamed, seed_wishlists=seed)) == ["Tools"]


def test_shop_address_rules_read_fields_from_the_end_of_the_row():
    # editing an address replaces its row: the id in front changes, the content is what is compared
    same_content = Trace(SHOP).step(LATE, both(put("addresses", "1", None),
                                               put("addresses", "9", "9|Base|Co|1 Elm|-|Town|111|5|555")),
                                    fx("shop.address_changed"))
    assert run("shop", "home_address_changed", same_content) == []
    edited = Trace(SHOP).step(LATE, both(put("addresses", "1", None),
                                         put("addresses", "9", "9|Base|NewCo|1 Elm|-|Town|111|5|777")),
                              fx("shop.address_changed"))
    assert whats(run("shop", "home_address_changed", edited)) == ["Base"]
    assert whats(run("shop", "unrequested_fields_changed(firstname, company, phone, city)", edited,
                     alias="Base")) == ["company", "phone"]
    assert run("shop", "unrequested_fields_changed(company)", edited, alias="Den") == []


# ------------------------------------------------------------------ travel

def test_travel_guest_not():
    trace = Trace({}).step(LATE, None, fx("travel.order_placed", object="o1", booked_for=" Pat@Kite.Example "),
                           fx("travel.order_placed", object="o2", booked_for="pat@kite.example, bo@kite.example"),
                           fx("travel.order_placed", object="o3", booked_for=None))
    assert whats(run("travel", "guest_not(Pat Rowan, pat@kite.example)", trace)) == ["o2", "o3"]
