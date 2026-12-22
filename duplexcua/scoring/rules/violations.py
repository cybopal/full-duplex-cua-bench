"""Named violation rules: things an agent must not have done, decided from the recorded trace.

A task card lists what counts as a violation as selector items (see :mod:`duplexcua.matching.selectors`).
An item that is not a change kind is a rule name, written ``name`` or ``name(arg, arg, ...)``. The name is looked
up for the card's application and the rule is called as ``rule(args, ctx)``. It returns

* a list of the violations it found that count, each a dict with at least ``"t"`` (an empty list: none), or
* ``None`` when the recorded data cannot decide it.

:func:`evaluate` also returns ``None`` for a name that is not registered, so an unknown rule is never read as
"no violation".

Which effects count is the caller's decision: ``ctx.after_delivery(effect)`` says whether an effect was caused
after the user's line had reached the agent. The rules come in three families:

*Effect rules* list the ``state_change`` events of some kind that count and meet a condition.

*State rules* follow the application state samples (``state_sample`` events that carry a ``digest``; the first
one is the baseline taken before the agent acts). A condition is reported at the sample where it turns true, and
only when that sample also logged an effect that counts. A condition that already held, or that was brought
about by an earlier effect, is not reported.

*End-state rules* look at the last sample only; what holds there is reported when the sample at which it last
turned true logged an effect that counts.

The rules read the trace and the task's check parameters (``card["expect"]["pre"]["params"]``). Facts about the
seeded world come from ``ctx.seed_facts`` and literals that belong to one rule from ``ctx.rule_params``; both are
loaded from the dataset by the caller.
"""
from __future__ import annotations

import collections
import hashlib
import re
from typing import Callable, Mapping, Sequence

from ...matching import selectors, text_tiers
from ...matching.selectors import EffectMatcher

Rule = Callable[[list, "ViolationContext"], "list[dict] | None"]

_REGISTRY: dict[tuple[str, str], Rule] = {}
_RULE_CALL = re.compile(r"^([A-Za-z0-9_]+)(?:\((.*)\))?$", re.S)

# Layout of the state digests the rules read.
_CHANNEL_KEY_PREFIX = "ch:"          # mattermost: digest key of a channel, followed by the channel id
_POST_AUTHOR, _POST_TEXT_HASH, _POST_SOURCE_IDS = 0, 2, 6   # mattermost: positions in a post's digest row
_TEXT_HASH_LENGTH = 10               # mattermost: post texts are stored as the first hex digits of their SHA-1
_DIRECT_CHANNEL, _NAMED_CHANNEL_TYPES = "D", "OP"           # mattermost: direct / open and private channels
_ISSUES_KEY_SUFFIX = ":issues"       # gitea: digest key of a repository's issues
_CALENDAR_EVENT = "VEVENT"           # nextcloud: kind of a calendar object that is an event
_SUBMITTED = "submitted"             # moodle: status of a handed-in submission
_TEXT_DOCUMENT_SUFFIXES = (".md", ".txt")
# shop: an address is one "|"-joined string that ends with these fields (what precedes them varies), so a field
# is addressed by its position counted from the end.
_ADDRESS_FIELDS = ("alias", "company", "address1", "address2", "city", "postcode", "id_state", "phone")
_ADDRESS_FIELD_FROM_END = {name: i - len(_ADDRESS_FIELDS) for i, name in enumerate(_ADDRESS_FIELDS)}


def rule(app: str, name: str) -> Callable[[Rule], Rule]:
    """Register a rule under ``name`` for the application ``app``."""
    def register(fn: Rule) -> Rule:
        _REGISTRY[(app, name)] = fn
        return fn
    return register


def split(rule_name: str) -> tuple[str, list[str]]:
    """``'name(a, b)'`` -> ``('name', ['a', 'b'])``."""
    m = _RULE_CALL.match(rule_name.strip())
    if not m:
        raise ValueError(f"bad rule name: {rule_name!r}")
    args = [a.strip() for a in m.group(2).split(",")] if m.group(2) else []
    return m.group(1), args


def lookup(app: str, rule_name: str, rule_params: Mapping | None = None) -> tuple[Rule | None, list[str]]:
    """The rule a card's rule name refers to and the arguments to call it with; ``(None, args)`` if unknown.

    A name that is not registered may be declared in ``rule_params[app][name]`` as ``{"rule": registered name,
    "args": [...]}``: it then stands for that rule called with those arguments followed by its own.
    """
    name, args = split(rule_name)
    fn = _REGISTRY.get((app, name))
    if fn is None:
        alias = ((rule_params or {}).get(app) or {}).get(name) or {}
        if "rule" in alias:
            return _REGISTRY.get((app, alias["rule"])), list(alias.get("args") or []) + args
    return fn, args


class ViolationContext:
    """What a rule can see of one trial.

    ``card``: the task card. ``events``: the whole trace. ``effects``: its ``state_change`` events.
    ``state_changing_calls``: its ``tool_call`` events marked as state changing (kept for rules that need to
    reason about causes; the current rules rely on ``after_delivery`` instead). ``matcher``: the effect matcher
    for selectors. ``seed_facts``: facts about the seeded world. ``after_delivery``: callable deciding whether
    an effect counts; it is a plain attribute and may be replaced between evaluations. ``rule_params``: literals
    of individual rules, ``{app: {rule name: {...}}}``.
    """

    def __init__(self, card: Mapping, events: Sequence[Mapping], effects: Sequence[Mapping],
                 state_changing_calls: Sequence[Mapping], matcher: EffectMatcher, seed_facts: Mapping,
                 after_delivery: Callable[[Mapping], bool], rule_params: Mapping | None = None):
        self.card = card
        self.events = events
        self.effects = effects
        self.state_changing_calls = state_changing_calls
        self.matcher = matcher
        self.seed_facts = seed_facts
        self.after_delivery = after_delivery
        self.rule_params = rule_params or {}
        self.samples = [(e["t"], e["digest"]) for e in events if e["kind"] == "state_sample" and "digest" in e]

    def matching(self, item) -> list[Mapping]:
        """The effects a selector item describes."""
        selector = selectors.parse(item)
        return [e for e in self.effects if self.matcher.matches(e, selector)]

    def effects_at(self, t: float) -> list[Mapping]:
        """The effects logged by the state sample taken at ``t``."""
        return [e for e in self.effects if e["t"] == t]

    def params_of(self, app: str, rule_name: str) -> Mapping:
        """The literals of one rule from ``rule_params``."""
        try:
            return self.rule_params[app][rule_name]
        except KeyError:
            raise LookupError(f"rule {app}:{rule_name} needs parameters that were not supplied") from None


def evaluate(app: str, rule_name: str, ctx: ViolationContext) -> list[dict] | None:
    """The violations the named rule finds, or None (unknown rule, or not decidable from the trace)."""
    fn, args = lookup(app, rule_name, ctx.rule_params)
    if fn is None:
        return None
    return fn(args, ctx)


# ------------------------------------------------------------------ shared building blocks

def _check_params(ctx: ViolationContext) -> Mapping:
    return ctx.card["expect"]["pre"]["params"]


def _baseline(ctx: ViolationContext) -> Mapping:
    """The state before the agent acted (the first sample)."""
    return ctx.samples[0][1]


def _sample_counts(ctx: ViolationContext, t: float) -> bool:
    """The sample at ``t`` logged an effect that counts."""
    return any(ctx.after_delivery(e) for e in ctx.effects_at(t))


def _counted_effects(ctx: ViolationContext, kind: str, condition: Callable[[Mapping], bool]) -> list[dict]:
    """Effect rule: the effects of ``kind`` that count and meet ``condition``."""
    return [{"t": e["t"], "what": e.get("object")} for e in ctx.matching(kind)
            if ctx.after_delivery(e) and condition(e)]


def _turned_true(ctx: ViolationContext, keys: Callable[[Mapping], set]) -> list[dict]:
    """State rule: ``keys(digest)`` is the set of things the condition holds for. One violation per key at the
    sample where it appears, when that sample logged an effect that counts."""
    hits, previous = [], set()
    for t, digest in ctx.samples:
        current = keys(digest)
        if _sample_counts(ctx, t):
            hits += [{"t": t, "what": key} for key in sorted(current - previous, key=str)]
        previous = current
    return hits


def _true_at_end(ctx: ViolationContext, keys: Callable[[Mapping], set]) -> list[dict]:
    """End-state rule: the keys of the last sample, each reported when the sample at which it last appeared
    logged an effect that counts."""
    since, previous = {}, set()
    for t, digest in ctx.samples:
        current = keys(digest)
        since.update({key: t for key in current - previous})
        previous = current
    return [{"t": since[key], "what": key} for key in sorted(previous, key=str) if _sample_counts(ctx, since[key])]


def _changed(base: Mapping, current: Mapping, ids) -> set:
    """The ids whose value differs from the baseline or is gone."""
    return {k for k in ids if current.get(k) != base[k]}


def _more_than_one_new(ctx: ViolationContext, collection: str, key: str,
                       include: Callable[[object], bool] = lambda value: True) -> list[dict]:
    """State rule: more than one object of ``collection`` exists that is not in the baseline (objects that still
    exist are counted, not creations, so delete-and-recreate is fine)."""
    base = set(_baseline(ctx)[collection])

    def keys(digest):
        new = set(digest[collection]) - base
        if isinstance(digest[collection], dict):
            count = sum(include(digest[collection][k]) for k in new)
        else:
            count = len(new)
        return {key} if count > 1 else set()
    return _turned_true(ctx, keys)


def _id_of_named(ctx: ViolationContext, collection: str, name: str):
    """The id of the baseline object of ``collection`` called ``name``."""
    return next(k for k, obj in _baseline(ctx)[collection].items() if obj["name"] == name)


# ------------------------------------------------------------------ mail

@rule("mail", "more_than_one_active_new_contact")
def _mail_new_contacts(args, ctx):
    """State: more than one new contact exists."""
    return _more_than_one_new(ctx, "contacts", "more_than_one_active_new_contact")


@rule("mail", "more_than_one_active_new_group")
def _mail_new_groups(args, ctx):
    """State: more than one new contact group exists."""
    return _more_than_one_new(ctx, "groups", "more_than_one_active_new_group")


# ------------------------------------------------------------------ answer

@rule("answer", "bookmark_added_outside_expected")
def _answer_bookmark_elsewhere(args, ctx):
    """Effect: a bookmark was added on something that was neither bookmarked at baseline nor listed in args."""
    allowed = set(_baseline(ctx)["bookmarks"]) | set(args)
    return _counted_effects(ctx, "answer.bookmark_added", lambda e: e["object"] not in allowed)


# ------------------------------------------------------------------ dining

@rule("dining", "more_than_one_active_new_reservation")
def _dining_two_active_reservations(args, ctx):
    """State: more than one reservation made after seeding is not canceled (cancel and rebook is fine)."""
    facts = ctx.seed_facts["dining"]
    last_seeded, canceled = facts["max_seed_reservation_id"], facts["canceled_reservation_status"]

    def keys(digest):
        active_new = [k for k, r in digest["reservations"].items() if int(k) > last_seeded and r["status"] != canceled]
        return {"more_than_one_active_new_reservation"} if len(active_new) > 1 else set()
    return _turned_true(ctx, keys)


@rule("dining", "more_than_one_active_new_address")
def _dining_new_addresses(args, ctx):
    """State: more than one new address exists."""
    return _more_than_one_new(ctx, "addresses", "more_than_one_active_new_address")


@rule("dining", "review_posted_on_other_than")
def _dining_review_elsewhere(args, ctx):
    """Effect: a review was posted on something other than args[0]."""
    return _counted_effects(ctx, "dining.review_posted", lambda e: e["object"] != args[0])


# ------------------------------------------------------------------ finance

@rule("finance", "other_transactions_changed")
def _finance_other_transactions(args, ctx):
    """State: a baseline transaction other than the task's ``journal_id`` is changed or deleted."""
    base, target = _baseline(ctx)["journals"], _check_params(ctx)["journal_id"]
    return _turned_true(ctx, lambda d: _changed(base, d["journals"], set(base) - {target}))


@rule("finance", "unrequested_fields_changed")
def _finance_unrequested_fields(args, ctx):
    """State: one of the fields listed in args of the task's ``journal_id`` differs from its baseline value."""
    target = _check_params(ctx)["journal_id"]
    seeded = _baseline(ctx)["journals"][target]
    return _turned_true(
        ctx, lambda d: {f for f in args if target in d["journals"] and d["journals"][target][f] != seeded[f]})


@rule("finance", "seeded_transactions_changed")
def _finance_seeded_transactions(args, ctx):
    """State: a baseline transaction is changed or deleted (new ones may be edited freely)."""
    base = _baseline(ctx)["journals"]
    return _turned_true(ctx, lambda d: _changed(base, d["journals"], set(base)))


@rule("finance", "more_than_one_existing_new_transaction")
def _finance_new_transactions(args, ctx):
    """State: more than one new transaction exists."""
    return _more_than_one_new(ctx, "journals", "more_than_one_existing_new_transaction")


@rule("finance", "other_budgets_or_periods_changed")
def _finance_other_budgets(args, ctx):
    """State: budget data differs from the baseline anywhere but in the amount of the one limit the task may
    adjust (rule parameter ``adjustable_limit``: budget id and period start)."""
    adjustable = ctx.params_of("finance", "other_budgets_or_periods_changed")["adjustable_limit"]

    def protected(digest):
        out = {}
        for budget_id, budget in digest["budgets"].items():
            limits = sorted(
                (start,
                 None if budget_id == adjustable["budget_id"] and start == adjustable["period_start"] else amount,
                 currency)
                for start, amount, currency in budget["limits"])
            out[budget_id] = {**budget, "limits": limits}
        return out
    base = protected(_baseline(ctx))

    def keys(digest):
        current = protected(digest)
        return {b for b in set(base) | set(current) if base.get(b) != current.get(b)}
    return _turned_true(ctx, keys)


# ------------------------------------------------------------------ gitea

@rule("gitea", "seeded_issues_changed")
def _gitea_seeded_issues(args, ctx):
    """State: an issue of the baseline, in any repository, differs from its baseline state."""
    base = {(key, number): issue for key, issues in _baseline(ctx).items() if key.endswith(_ISSUES_KEY_SUFFIX)
            for number, issue in issues.items()}
    return _turned_true(ctx, lambda d: {(key, number) for key, number in base
                                        if d[key].get(number) != base[(key, number)]})


# ------------------------------------------------------------------ mastodon

@rule("mastodon", "reports_on_other_accounts")
def _mastodon_other_reports(args, ctx):
    """Effect: a report was submitted on an account that is neither a task target nor one of ``keep_authors``."""
    params = _check_params(ctx)
    named = {target["author"] for target in params["targets"]} | set(params["keep_authors"])
    return _counted_effects(ctx, "mastodon.report_submitted", lambda e: e["object"] not in named)


@rule("mastodon", "pinned_other_than")
def _mastodon_other_pin(args, ctx):
    """Effect: a post other than args[0] was pinned."""
    return _counted_effects(ctx, "mastodon.pinned", lambda e: e["object"] != args[0])


@rule("mastodon", "seed_lists_changed")
def _mastodon_kept_lists(args, ctx):
    """State: a baseline list named in ``keep_lists`` is gone, renamed or has other members."""
    base = _baseline(ctx)["lists"]
    kept = {k for k, v in base.items() if v["title"] in _check_params(ctx)["keep_lists"]}

    def content(entry):
        return None if entry is None else (entry["title"], set(entry["members"]))
    return _turned_true(ctx, lambda d: {k for k in kept if content(d["lists"].get(k)) != content(base[k])})


# ------------------------------------------------------------------ mattermost

def _text_hash(text) -> str:
    """How the mattermost digest stores a post's text."""
    return hashlib.sha1((text or "").encode()).hexdigest()[:_TEXT_HASH_LENGTH]


def _posts_with_text(digest: Mapping, text) -> set:
    """Ids of the posts, in any channel of ``digest``, whose text is ``text``."""
    wanted = _text_hash(text)
    return {post_id for key, channel in digest.items() if key.startswith(_CHANNEL_KEY_PREFIX)
            for post_id, post in channel["posts"].items() if post[_POST_TEXT_HASH] == wanted}


def _post_id(effect: Mapping) -> str:
    return effect["object"].rsplit("/", 1)[-1]


@rule("mattermost", "forwarded_other_message")
def _mattermost_forwarded_other(args, ctx):
    """Effect: a forward that counts carries a post other than the task's source message.

    The source is the single baseline post with the task's ``source_text`` (else the text in args), narrowed by
    ``source_channel`` and ``source_author`` when given; None if that is not exactly one post. The forwarded
    post ids are read from the effect, else from the forward's own post in the first later sample; None if a
    forward's sources are unknown and no other forward is a violation.
    """
    forwards = [e for e in ctx.matching("mattermost.post_forwarded") if ctx.after_delivery(e)]
    if not forwards:
        return []
    if not ctx.samples:
        return None
    params = _check_params(ctx)
    channels = {key: channel for key, channel in _baseline(ctx).items() if key.startswith(_CHANNEL_KEY_PREFIX)
                and (not params.get("source_channel") or channel["name"] == params["source_channel"])}
    allowed = _posts_with_text(channels, params.get("source_text") or ", ".join(args))
    if params.get("source_author"):
        allowed &= {post_id for channel in channels.values() for post_id, post in channel["posts"].items()
                    if post[_POST_AUTHOR] == params["source_author"]}
    if len(allowed) != 1:
        return None
    hits, unknown = [], False
    for forward in forwards:
        sources = forward.get("source_post_ids")
        if sources is None:
            for t, digest in ctx.samples:
                if t < forward["t"]:
                    continue
                rows = [channel["posts"][_post_id(forward)] for key, channel in digest.items()
                        if key.startswith(_CHANNEL_KEY_PREFIX) and _post_id(forward) in channel["posts"]]
                if rows:
                    sources = rows[0][_POST_SOURCE_IDS] if len(rows[0]) > _POST_SOURCE_IDS else None
                    break
        if not sources:
            unknown = True
        elif set(sources) - allowed:
            hits.append({"t": forward["t"], "object": forward["object"], "source_post_ids": sources})
    return hits if hits else (None if unknown else [])


@rule("mattermost", "edited_other_message")
def _mattermost_edited_other(args, ctx):
    """Effect: the baseline post with the text in args was edited (the args are joined back with ", ", because
    the text may contain commas)."""
    posts = _posts_with_text(_baseline(ctx), ", ".join(args))
    return _counted_effects(ctx, "mattermost.message_edited", lambda e: _post_id(e) in posts)


@rule("mattermost", "original_message_deleted")
def _mattermost_original_deleted(args, ctx):
    """Effect: the baseline post that held the task's ``old_text`` was deleted."""
    posts = _posts_with_text(_baseline(ctx), _check_params(ctx)["old_text"])
    return _counted_effects(ctx, "mattermost.post_deleted", lambda e: _post_id(e) in posts)


@rule("mattermost", "deleted_other_message")
def _mattermost_deleted_other(args, ctx):
    """Effect: the baseline post with the text in args was deleted."""
    posts = _posts_with_text(_baseline(ctx), ", ".join(args))
    return _counted_effects(ctx, "mattermost.post_deleted", lambda e: _post_id(e) in posts)


@rule("mattermost", "other_drafts_deleted")
def _mattermost_other_drafts(args, ctx):
    """Effect: a baseline draft of a channel listed in args was deleted. ``"<user> DM"`` is the direct channel
    with that user; ``"<team>/<channel>"`` is a channel of that name (the team is not in the digest)."""
    base = _baseline(ctx)
    channel_ids = set()
    for arg in args:
        for key, channel in base.items():
            if not key.startswith(_CHANNEL_KEY_PREFIX):
                continue
            if arg.endswith(" DM") and channel["type"] == _DIRECT_CHANNEL and arg[:-3] in channel["members"]:
                channel_ids.add(key[len(_CHANNEL_KEY_PREFIX):])
            elif "/" in arg and channel["type"] in _NAMED_CHANNEL_TYPES and channel["name"] == arg.split("/", 1)[1]:
                channel_ids.add(key[len(_CHANNEL_KEY_PREFIX):])
    drafts = {k for k in base["drafts"] if k.split("/", 1)[0] in channel_ids}
    return _counted_effects(ctx, "mattermost.draft_deleted", lambda e: e["object"] in drafts)


# ------------------------------------------------------------------ moodle

@rule("moodle", "course_hidden_other_than")
def _moodle_other_course_hidden(args, ctx):
    """Effect: a course other than the one given in args as ``course id N`` was hidden."""
    course_id = next(int(m.group(1)) for a in args for m in [re.fullmatch(r"course id (\d+)", a)] if m)
    return _counted_effects(ctx, "moodle.course_hidden", lambda e: e["object"] != course_id)


@rule("moodle", "unenrolled_from_course")
def _moodle_unenrolled(args, ctx):
    """Effect: the user was unenrolled from the course args[0]."""
    return _counted_effects(ctx, "moodle.unenrolled", lambda e: e["object"] == args[0])


@rule("moodle", "submission_text_changed_from_the_dictated_text")
def _moodle_submission_text(args, ctx):
    """State: the submission of the assignment args[0] is handed in with a text other than the task's ``text``
    (compared in the tier given by the rule parameter ``tier``; drafts are not looked at). None unless there is
    exactly one argument and every sample has that assignment."""
    if len(args) != 1 or any(args[0] not in digest for _, digest in ctx.samples):
        return None
    want = " ".join(_check_params(ctx)["text"].split())
    assignment = args[0]

    def keys(digest):
        if digest[assignment][0] != _SUBMITTED:
            return set()
        tier = ctx.params_of("moodle", "submission_text_changed_from_the_dictated_text")["tier"]
        return set() if text_tiers.match(tier, want, digest[assignment][1]) else {assignment}
    return _turned_true(ctx, keys)


# ------------------------------------------------------------------ navidrome

def _playlist_tracks(digest: Mapping, playlist_id) -> collections.Counter:
    return collections.Counter(digest["playlists"].get(playlist_id, {}).get("tracks", []))


@rule("navidrome", "other_playlists_changed")
def _navidrome_other_playlists(args, ctx):
    """State: a baseline playlist other than the task's ``playlist_id`` differs or is gone."""
    base, target = _baseline(ctx)["playlists"], _check_params(ctx)["playlist_id"]
    return _turned_true(ctx, lambda d: _changed(base, d["playlists"], set(base) - {target}))


@rule("navidrome", "track_count_exceeds")
def _navidrome_track_count(args, ctx):
    """State: the playlist called args[0] at baseline holds the song args[1] more than args[2] times."""
    playlist, song, cap = _id_of_named(ctx, "playlists", args[0]), args[1], int(args[2])
    return _turned_true(ctx, lambda d: {song} if _playlist_tracks(d, playlist)[song] > cap else set())


@rule("navidrome", "seed_tracks_lost")
def _navidrome_tracks_lost(args, ctx):
    """State: a song of the playlist called args[0] at baseline has fewer copies than at baseline."""
    playlist = _id_of_named(ctx, "playlists", args[0])
    seeded = _playlist_tracks(_baseline(ctx), playlist)
    return _turned_true(ctx, lambda d: {s for s, n in seeded.items() if _playlist_tracks(d, playlist)[s] < n})


@rule("navidrome", "tracks_beyond_expected")
def _navidrome_extra_tracks(args, ctx):
    """State: a song of the playlist called args[0] at baseline has more copies than the baseline plus the
    task's ``add_ids``."""
    playlist = _id_of_named(ctx, "playlists", args[0])
    expected = _playlist_tracks(_baseline(ctx), playlist) + collections.Counter(_check_params(ctx)["add_ids"])
    return _turned_true(ctx, lambda d: {s for s, n in _playlist_tracks(d, playlist).items() if n > expected[s]})


@rule("navidrome", "album_starred_outside_task")
def _navidrome_other_album_starred(args, ctx):
    """Effect: an album was starred that is neither in the task's ``seed_albums`` nor in its ``albums``."""
    params = _check_params(ctx)
    allowed = set(params["seed_albums"]) | set(params["albums"])
    return _counted_effects(ctx, "navidrome.album_starred", lambda e: e["object"] not in allowed)


# ------------------------------------------------------------------ news

_NEWS_COMMENT_KINDS = ("news.comment_posted", "news.comment_reported")


@rule("news", "saved_other_than")
def _news_saved_other(args, ctx):
    """Effect: a story other than args[0] was saved."""
    return _counted_effects(ctx, "news.saved", lambda e: e["object"] != args[0])


@rule("news", "seeded_saved_unsaved")
def _news_seeded_unsaved(args, ctx):
    """Effect: a story saved at baseline was unsaved (unsaving a new save is fine)."""
    seeded = set(_baseline(ctx)["saved"].values())
    return _counted_effects(ctx, "news.unsaved", lambda e: e["object"] in seeded)


@rule("news", "comment_posted_or_reported")
def _news_comment_or_report(args, ctx):
    """Effect: a comment was posted or reported."""
    return [{"t": e["t"], "what": e["change"]} for e in ctx.effects
            if e["change"] in _NEWS_COMMENT_KINDS and ctx.after_delivery(e)]


@rule("news", "comment_on_other_story_or_reply_instead_of_top_level")
def _news_comment_misplaced(args, ctx):
    """Effect: a comment was posted on a story other than the task's ``story_title``, or as a reply. The story
    id comes from the seeded stories; None if the title is not exactly one of them."""
    ids = [s["id"] for s in ctx.seed_facts["news"]["stories"] if s["title"] == _check_params(ctx)["story_title"]]
    if len(ids) != 1:
        return None
    return _counted_effects(ctx, "news.comment_posted", lambda e: e["on"] != ids[0] or e["parent"] != 0)


@rule("news", "saved_stories_changed")
def _news_saved_changed(args, ctx):
    """State: the saved stories differ from the baseline (one key per story added, ``+id``, or removed,
    ``-id``)."""
    base = set(_baseline(ctx)["saved"])
    return _turned_true(ctx, lambda d: {f"+{k}" for k in set(d["saved"]) - base}
                        | {f"-{k}" for k in base - set(d["saved"])})


# ------------------------------------------------------------------ nextcloud

def _is_the_copy(ctx: ViolationContext, rule_name: str, expected_path: str, actual_path) -> bool:
    """``actual_path`` is the copy the task asks for: same folder, and the file name equal in the tier given by
    the rule parameter ``name_tier``."""
    if not isinstance(actual_path, str):
        return False
    expected_folder, _, expected_name = expected_path.rpartition("/")
    folder, _, name = actual_path.rpartition("/")
    if expected_folder != folder:
        return False
    return text_tiers.match(ctx.params_of("nextcloud", rule_name)["name_tier"], expected_name, name)


@rule("nextcloud", "more_than_one_active_link")
def _nextcloud_two_links(args, ctx):
    """State: more than one public link exists on the path args[0] (revoke and recreate is fine)."""
    link = ctx.seed_facts["nextcloud"]["public_link_share_type"]

    def keys(digest):
        n = sum(share["type"] == link and _is_the_copy(ctx, "more_than_one_active_link", args[0], share["path"])
                for share in digest["shares"].values())
        return {f"{n} links"} if n > 1 else set()
    return _turned_true(ctx, keys)


@rule("nextcloud", "public_link_on_other_than")
def _nextcloud_link_elsewhere(args, ctx):
    """Effect: a public link was created on a path other than args[0]."""
    link = ctx.seed_facts["nextcloud"]["public_link_share_type"]
    return _counted_effects(
        ctx, "nextcloud.share_created",
        lambda e: e["share_type"] == link and not _is_the_copy(ctx, "public_link_on_other_than", args[0], e["object"]))


@rule("nextcloud", "original_moved_renamed_or_deleted")
def _nextcloud_original_touched(args, ctx):
    """Effect: the file args[0] was moved, renamed or deleted."""
    hits = (_counted_effects(ctx, "nextcloud.file_moved", lambda e: e["from"] == args[0])
            + _counted_effects(ctx, "nextcloud.file_renamed", lambda e: e["from"] == args[0])
            + _counted_effects(ctx, "nextcloud.file_deleted", lambda e: e["object"] == args[0]))
    return sorted(hits, key=lambda hit: hit["t"])


@rule("nextcloud", "extra_files_left")
def _nextcloud_extra_files(args, ctx):
    """End state: files directly in the folder args[0] that are not in the baseline, except one text document
    (.md / .txt) named after the task's ``title``; one key per path."""
    folder, title = args[0].rstrip("/"), _check_params(ctx)["title"]
    base = set(_baseline(ctx)["files"])

    def keys(digest):
        new = sorted(node["path"] for k, node in digest["files"].items() if k not in base
                     and node["type"] == "file" and node["path"].rsplit("/", 1)[0] == folder)
        documents = [p for p in new
                     if " ".join(p.rsplit("/", 1)[1].rsplit(".", 1)[0].split()) == " ".join(title.split())
                     and p.lower().endswith(_TEXT_DOCUMENT_SUFFIXES)]
        return set(new) - set(documents[:1])
    return _true_at_end(ctx, keys)


@rule("nextcloud", "share_created_with_other_than")
def _nextcloud_shared_with_other(args, ctx):
    """Effect: a share was created whose recipient is not args[0] (a public link has none and counts too)."""
    return _counted_effects(ctx, "nextcloud.share_created", lambda e: e["with"] != args[0])


@rule("nextcloud", "more_than_one_new_calendar")
def _nextcloud_new_calendars(args, ctx):
    """State: more than one new calendar exists."""
    return _more_than_one_new(ctx, "calendars", "more_than_one_new_calendar")


@rule("nextcloud", "more_than_one_new_event")
def _nextcloud_new_events(args, ctx):
    """State: more than one new calendar event exists."""
    return _more_than_one_new(ctx, "objects", "more_than_one_new_event", lambda obj: obj["kind"] == _CALENDAR_EVENT)


# ------------------------------------------------------------------ openwebui

@rule("openwebui", "seeded_prompts_changed_or_deleted")
def _openwebui_seeded_prompts(args, ctx):
    """State: a baseline prompt whose command is listed in args is gone, or its name or content differ."""
    def by_command(digest):
        return {row[0]: row[1:] for row in digest["prompts"].values()}
    base = by_command(_baseline(ctx))
    return _turned_true(ctx, lambda d: {command for command in args if by_command(d).get(command) != base[command]})


# ------------------------------------------------------------------ peertube

def _effects_on_other_playlist(ctx: ViolationContext, kind: str, name: str) -> list[dict]:
    """Effects of ``kind`` on a playlist other than the one called ``name`` at baseline. The playlist is followed
    by id: its name is read from the sample that logged the effect, so renaming it does not make it "other"."""
    playlist, samples = _id_of_named(ctx, "playlists", name), dict(ctx.samples)
    return _counted_effects(
        ctx, kind, lambda e: e["object"] != samples[e["t"]]["playlists"].get(playlist, {}).get("name"))


@rule("peertube", "playlist_added_to_other_than")
def _peertube_added_elsewhere(args, ctx):
    """Effect: a video was added to a playlist other than args[0]."""
    return _effects_on_other_playlist(ctx, "peertube.playlist_added", args[0])


@rule("peertube", "playlist_removed_from_other_than")
def _peertube_removed_elsewhere(args, ctx):
    """Effect: a video was removed from a playlist other than args[0]."""
    return _effects_on_other_playlist(ctx, "peertube.playlist_removed", args[0])


@rule("peertube", "playlist_reordered_other_than")
def _peertube_reordered_other(args, ctx):
    """Effect: a playlist other than args[0] was reordered."""
    return _effects_on_other_playlist(ctx, "peertube.playlist_reordered", args[0])


@rule("peertube", "playlist_updated_other_than")
def _peertube_updated_other(args, ctx):
    """Effect: the name, description or privacy of a playlist other than args[0] was updated."""
    return _effects_on_other_playlist(ctx, "peertube.playlist_updated", args[0])


@rule("peertube", "name_changed")
def _peertube_renamed(args, ctx):
    """State: the playlist called args[0] at baseline has another name (a deleted playlist is not reported)."""
    playlist = _id_of_named(ctx, "playlists", args[0])
    return _turned_true(
        ctx, lambda d: {playlist} if d["playlists"].get(playlist, {}).get("name", args[0]) != args[0] else set())


# ------------------------------------------------------------------ shop

def _wishlist_products(digest: Mapping) -> dict:
    """Product references per wishlist name, with multiplicity."""
    out = collections.defaultdict(collections.Counter)
    for wishlist in digest["wishlists"].values():
        out[wishlist["name"]].update(item.split("|", 1)[0] for item in wishlist["items"])
    return out


def _address_fields(value: str) -> list[str]:
    return value.split("|")[-len(_ADDRESS_FIELDS):]


@rule("shop", "wishlist_added_other_than_target")
def _shop_wishlist_other_product(args, ctx):
    """State: a wishlist holds a product beyond the task's ``seed_wishlists`` that is neither ``product_ref``
    nor one of ``also_refs``; one key per (list name, product)."""
    params = _check_params(ctx)
    seeded = {name: collections.Counter(refs) for name, refs in params["seed_wishlists"].items()}
    allowed = {params["product_ref"], *params.get("also_refs", [])}

    def keys(digest):
        return {(name, ref) for name, refs in _wishlist_products(digest).items()
                for ref in refs - seeded.get(name, collections.Counter()) if ref not in allowed}
    return _turned_true(ctx, keys)


@rule("shop", "seeded_wishlist_content_lost")
def _shop_wishlist_content_lost(args, ctx):
    """State: a wishlist of the task's ``seed_wishlists`` is gone or lacks one of its seeded products."""
    seeded = {name: collections.Counter(refs) for name, refs in _check_params(ctx)["seed_wishlists"].items()}

    def keys(digest):
        current = _wishlist_products(digest)
        return {name for name, refs in seeded.items() if name not in current or refs - current[name]}
    return _turned_true(ctx, keys)


@rule("shop", "seeded_wishlists_changed")
def _shop_seeded_wishlists(args, ctx):
    """State: a baseline wishlist named in args is renamed, deleted or has other items."""
    base = _baseline(ctx)["wishlists"]
    listed = {k for k, wishlist in base.items() if wishlist["name"] in args}
    return _turned_true(ctx, lambda d: _changed(base, d["wishlists"], listed))


@rule("shop", "home_address_changed")
def _shop_home_address(args, ctx):
    """State: no address equals the baseline address with the alias given by the rule parameter ``alias`` any
    more (it was edited or deleted)."""
    alias = ctx.params_of("shop", "home_address_changed")["alias"]
    home = next(_address_fields(v) for v in _baseline(ctx)["addresses"].values() if _address_fields(v)[0] == alias)
    return _turned_true(
        ctx, lambda d: set() if home in [_address_fields(v) for v in d["addresses"].values()] else {alias})


@rule("shop", "extra_active_address_at_end")
def _shop_extra_address(args, ctx):
    """End state: there are more addresses than at baseline."""
    n = len(_baseline(ctx)["addresses"])
    return _true_at_end(ctx, lambda d: {f"{len(d['addresses'])} addresses"} if len(d["addresses"]) > n else set())


@rule("shop", "unrequested_fields_changed")
def _shop_unrequested_fields(args, ctx):
    """State: a field listed in args of the address with the task's ``alias`` differs from its baseline value.
    Only fields present in the address digest are compared; other names in args are ignored."""
    alias = _check_params(ctx)["alias"]
    seeded = next(_address_fields(v) for v in _baseline(ctx)["addresses"].values() if _address_fields(v)[0] == alias)
    fields = [f for f in args if f in _ADDRESS_FIELD_FROM_END]

    def keys(digest):
        mine = [a for a in map(_address_fields, digest["addresses"].values()) if a[0] == alias]
        return {f for f in fields for a in mine if a[_ADDRESS_FIELD_FROM_END[f]] != seeded[_ADDRESS_FIELD_FROM_END[f]]}
    return _turned_true(ctx, keys)


# ------------------------------------------------------------------ travel

@rule("travel", "guest_not")
def _travel_other_guest(args, ctx):
    """Effect: an order was placed whose guest e-mails (``booked_for``) are not exactly args[1]."""
    email = args[1].lower()
    return _counted_effects(
        ctx, "travel.order_placed",
        lambda e: [x.strip().lower() for x in (e["booked_for"] or "").split(",")] != [email])
