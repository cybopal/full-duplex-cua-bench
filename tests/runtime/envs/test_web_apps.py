"""The application modules: interface, page rules built from data, seeded facts, changes between digests.

All data here is invented. Each test that needs a dataset writes one under ``tmp_path``.
"""
import asyncio
import importlib
import inspect
import json
from types import SimpleNamespace

import pytest

from duplexcua.envs.web.apps import APP_NAMES, context_line, flat_diff, get_app
from duplexcua.envs.web.apps.page_rules import PageRules, url_predicate
from duplexcua.tasks import DatasetError


def write(root, relative, content):
    path = root / "env/web" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content))


@pytest.fixture
def data(tmp_path, monkeypatch):
    """An empty dataset directory that the modules under test read."""
    monkeypatch.setenv("DUPLEXCUA_DATA", str(tmp_path))
    monkeypatch.delenv("DUPLEXCUA_WEB_SEED_DIR", raising=False)
    return tmp_path


def fresh(name):
    """The application module with nothing cached from another dataset."""
    return importlib.reload(get_app(name))


class Page:
    """Records where it was sent."""

    def __init__(self):
        self.visited = []

    async def goto(self, url):
        self.visited.append(url)


# ------------------------------------------------------------------ interface

@pytest.mark.parametrize("name", APP_NAMES)
def test_module_interface(name):
    app = get_app(name)
    assert inspect.iscoroutinefunction(app.login) and inspect.iscoroutinefunction(app.start)
    assert list(inspect.signature(app.start).parameters) == ["page", "start_url"]
    assert callable(app.state_digest) and callable(app.commits)
    assert app.PREDICATES and all(key.startswith(name + ".") and callable(fn) for key, fn in app.PREDICATES.items())
    assert isinstance(app.DISPLAY_NAME, str) and isinstance(app.ACCOUNT, str) and app.BASE_URL.startswith("http://")


@pytest.mark.parametrize("name", APP_NAMES)
def test_import_needs_no_dataset_and_rules_load_on_use(name, data):
    app = fresh(name)
    if name == "moodle":
        assert not hasattr(app, "DOM_PREDICATES")
        return
    with pytest.raises(DatasetError):
        len(app.DOM_PREDICATES)
    write(data, "seed/openwebui/seed_manifest.json", {"chats": {}})  # selectors may name seeded ids
    write(data, "seed/peertube/seed_manifest.json", {"videos": {}})
    write(data, f"apps/{name}.json", {"dom_predicates": {f"{name}.shown": {"any": [{"selector": "main", "text": []}]}},
                                      "facts": {}})
    assert dict(app.DOM_PREDICATES) == {f"{name}.shown": {"any": [{"selector": "main", "text": []}]}}


def test_context_line_names_site_and_account():
    signed_in = SimpleNamespace(__name__="x.notes", DISPLAY_NAME="Notebook", ACCOUNT="sam")
    assert context_line(signed_in) == ("[Context] You are operating this computer for Jordan Lee, who is signed in to "
                                       "Notebook as sam.")
    assert context_line(SimpleNamespace(__name__="x.notes")).endswith("who is signed in to notes.")


def test_flat_diff_lists_changed_top_level_keys():
    assert flat_diff({"a": 1, "b": [1], "c": None}, {"a": 2, "b": [1], "d": 0}) == {
        "a": {"before": 1, "after": 2}, "d": {"before": None, "after": 0}}


# ------------------------------------------------------------------ page rules

def test_url_specifications():
    predicates = {"notes.list": lambda url: url.endswith("/list")}
    conditions = {"ends": lambda *suffixes: lambda url: url.endswith(suffixes)}
    assert url_predicate("notes.list", predicates, conditions) is predicates["notes.list"]
    ends = url_predicate({"where": "ends", "args": ["/a", "/b"]}, predicates, conditions)
    assert ends("http://h/b") and not ends("http://h/c")
    either = url_predicate({"any_of": ["notes.list", {"where": "ends", "args": ["/a"]}]}, predicates, conditions)
    assert either("http://h/list") and either("http://h/a") and not either("http://h/b")


def test_page_rules_are_built_from_data_once(data):
    write(data, "apps/notes.json", {"facts": {}, "dom_predicates": {
        "notes.page_ready": {"url": "notes.list", "any": [{"selector": "a[href='/n/{note:first}']", "text": ["Title"]}]},
        "notes.dialog": {"in_viewport": False, "any": [{"selector": "dialog", "frame": "#f", "text": []}]}}})
    predicates = {"notes.list": lambda url: url.endswith("/list")}
    rules = PageRules("notes", predicates, expand=lambda text: text.replace("{note:first}", "17"))
    assert list(rules) == ["notes.page_ready", "notes.dialog"] and len(rules) == 2 and "notes.dialog" in rules
    assert rules["notes.page_ready"] == {"url": predicates["notes.list"],
                                         "any": [{"selector": "a[href='/n/17']", "text": ["Title"]}]}
    assert rules["notes.dialog"] == {"in_viewport": False, "any": [{"selector": "dialog", "frame": "#f", "text": []}]}
    assert rules.get("notes.other") is None
    write(data, "apps/notes.json", {"facts": {}, "dom_predicates": {}})
    assert len(rules) == 2


# ------------------------------------------------------------------ start pages

def test_start_maps_the_canonical_origin(data):
    gitea, page = fresh("gitea"), Page()
    asyncio.run(gitea.start(page, "http://localhost:13000/team/notes/issues?state=open#top"))
    assert page.visited == [gitea.BASE_URL + "/team/notes/issues?state=open#top"]


def test_mail_start_requires_its_origin():
    mail, page = get_app("mail"), Page()
    asyncio.run(mail.start(page, mail.TASK_ORIGIN + "/?_task=mail"))
    assert page.visited == [mail.BASE_URL + "/?_task=mail"]
    with pytest.raises(AssertionError):
        asyncio.run(mail.start(page, "http://localhost:1/?_task=mail"))


def test_openwebui_fills_in_seeded_chat_ids(data):
    write(data, "seed/openwebui/seed_manifest.json", {"chats": {"first": "c-0001", "second": "c-0002"}})
    write(data, "apps/openwebui.json", {"facts": {}, "dom_predicates": {"openwebui.menu": {
        "url": "openwebui.chat_workspace", "any": [{"selector": "a[href='/c/{chat:second}']", "text": []}]}}})
    app, page = fresh("openwebui"), Page()
    asyncio.run(app.start(page, "http://localhost:19000/c/{chat:first}"))
    assert page.visited == [app.BASE_URL + "/c/c-0001"]
    assert app.DOM_PREDICATES["openwebui.menu"]["any"][0]["selector"] == "a[href='/c/c-0002']"
    assert app.DOM_PREDICATES["openwebui.menu"]["url"] is app.PREDICATES["openwebui.chat_workspace"]


# ------------------------------------------------------------------ conditions that depend on seeded facts

def test_answer_question_groups(data):
    write(data, "seed/answer/seed_manifest.json", {"ids": {"q_one": "101", "q_two": "202", "q_three": "303"}})
    write(data, "apps/answer.json", {"dom_predicates": {"answer.thread": {
        "url": {"where": "on_question", "args": ["q_three"]}, "any": [{"selector": "main", "text": []}]}},
        "facts": {"question_groups": {"answer.target_question_open": ["q_one", "q_two"], "answer.thread_open": [],
                                      "answer.question_to_answer_open": ["q_three"]}}})
    app = fresh("answer")
    target = app.PREDICATES["answer.target_question_open"]
    assert target("http://h/questions/101") and target("http://h/questions/202/some-title/")
    assert not target("http://h/questions/303") and not target("http://h/questions")
    assert not app.PREDICATES["answer.thread_open"]("http://h/questions/101")
    assert app.DOM_PREDICATES["answer.thread"]["url"]("http://h/questions/303/x")
    assert app.PREDICATES["answer.bookmarks_open"](f"http://h/users/{app.USER}/bookmarks")


def test_mattermost_listed_paths(data):
    write(data, "apps/mattermost.json", {"dom_predicates": {}, "facts": {
        "join_teams": ["/team-two"],
        "path_suffixes": {"mattermost.destination_open": ["/channels/alpha"], "mattermost.new_channel_open": [],
                          "mattermost.dm_open": ["/messages/@sam"]}}})
    app = fresh("mattermost")
    assert app.PREDICATES["mattermost.destination_open"]("http://h/team-one/channels/alpha/")
    assert not app.PREDICATES["mattermost.destination_open"]("http://h/team-one/channels/beta")
    assert not app.PREDICATES["mattermost.new_channel_open"]("http://h/team-one/channels/alpha")
    assert app.PREDICATES["mattermost.dm_open"]("http://h/team-one/messages/@sam")
    assert app.PREDICATES["mattermost.joined_team_open"]("http://h/team-two/channels/x")
    assert app.PREDICATES["mattermost.joining_team"]("http://h/select_team")
    assert not app.PREDICATES["mattermost.joining_team"]("http://h/team-one/channels/x")


def test_mastodon_private_thread_pages(data):
    write(data, "seed/mastodon/seed_manifest.json", {"statuses": {"dm_sam_1": "9001", "dm_kim_1": "9002", "post": "9003"},
                                                     "accounts": {"jordan_lee": "77"}})
    write(data, "apps/mastodon.json", {"dom_predicates": {}, "facts": {"dm_thread_prefixes": ["dm_sam_"]}})
    app = fresh("mastodon")
    thread = app.PREDICATES["mastodon.dm_thread_open"]
    assert thread("http://h/@sam/9001") and not thread("http://h/@kim/9002") and not thread("http://h/@sam")
    assert app.PREDICATES["mastodon.own_profile_open"]("http://h/@jordan_lee/")


def test_news_target_stories(data):
    write(data, "apps/news.json", {"dom_predicates": {}, "facts": {"target_slugs": ["a-new-bridge"]}})
    app = fresh("news")
    assert app.PREDICATES["news.target_story_open"]("http://h/2030/01/02/a-new-bridge/")
    assert not app.PREDICATES["news.target_story_open"]("http://h/2030/01/02/another-story/")
    assert not app.PREDICATES["news.target_story_open"]("http://h/category/a-new-bridge/")


def test_peertube_watch_pages_of_seeded_videos(data):
    write(data, "seed/peertube/seed_manifest.json", {"videos": {"first": {"shortUUID": "aaaa1111"},
                                                                 "second": {"shortUUID": "bbbb2222"}}})
    write(data, "apps/peertube.json", {"facts": {}, "dom_predicates": {"peertube.choice": {
        "url": {"any_of": [{"where": "path_starts", "args": ["/search"]}, {"where": "watch_of", "args": ["second"]}]},
        "any": [{"selector": "a[href='/w/{video:first}']", "text": ["Clip"]}]}}})
    rule = fresh("peertube").DOM_PREDICATES["peertube.choice"]
    assert rule["url"]("http://h/search?q=x") and rule["url"]("http://h/w/bbbb2222/")
    assert not rule["url"]("http://h/w/aaaa1111")
    assert rule["any"] == [{"selector": "a[href='/w/aaaa1111']", "text": ["Clip"]}]


def test_travel_results_of_one_search(data):
    write(data, "apps/travel.json", {"facts": {}, "dom_predicates": {"travel.results": {
        "url": {"where": "results_for", "args": ["4", "2030-01-02", "2030-01-05", "2"]},
        "any": [{"selector": ".room", "text": []}]}}})
    url = fresh("travel").DOM_PREDICATES["travel.results"]["url"]
    query = "controller=category&id_category=4&date_from=2030-01-02&date_to=2030-01-05&occupancy[0][adults]=2"
    assert url("http://h/index.php?" + query)
    assert not url("http://h/index.php?" + query.replace("adults]=2", "adults]=3"))
    assert not url("http://h/index.php?" + query.replace("category&", "product&"))


# ------------------------------------------------------------------ changes between digests

def test_gitea_changes_are_reported_per_tracked_repository(data):
    write(data, "apps/gitea.json", {"dom_predicates": {}, "facts": {"repos": ["team/notes"]}})
    app = fresh("gitea")
    prev = {"team/notes:branches": {"main": "c1"}, "other/repo:branches": {"main": "x1"}}
    cur = {"team/notes:branches": {"main": "c2", "draft": "c2"}, "other/repo:branches": {"main": "x2"},
           "team/notes:issues": {"3": {"title": "t", "body": "", "state": "open", "labels": [], "assignees": [],
                                       "milestone": None}}}
    assert app.commits(prev, cur) == [
        {"kind": "gitea.branch_created", "object": "team/notes:draft"},
        {"kind": "gitea.commit_pushed", "object": "team/notes:draft", "head": "c2"},
        {"kind": "gitea.commit_pushed", "object": "team/notes:main", "head": "c2"},
        {"kind": "gitea.issue_changed", "object": "team/notes#3", "fields": ["created"]}]
    assert app.commits(cur, cur) == []


def test_nextcloud_ignores_the_first_etag_changes_of_a_new_file(data):
    write(data, "apps/nextcloud.json", {"dom_predicates": {}, "facts": {"colleagues": ["sam"]}})
    app = fresh("nextcloud")

    def digest(etag, content, transfers=()):
        return {"files": {"5": {"path": "/Plan.md", "type": "file", "etag": etag, "hash": content}},
                "transfers:sam": list(transfers)}
    assert app.commits({"files": {}}, digest("e1", "h1")) == [{"kind": "nextcloud.file_created", "object": "/Plan.md"}]
    assert app.commits(digest("e1", "h1"), digest("e2", "h2")) == []
    assert app.commits(digest("e2", "h2"), digest("e2", "h2")) == []
    assert app.commits(digest("e2", "h2"), digest("e2", "h2")) == []
    assert app.commits(digest("e2", "h2"), digest("e3", "h2")) == []  # a new etag with the same content
    assert app.commits(digest("e3", "h2"), digest("e4", "h4", ["t9"])) == [
        {"kind": "nextcloud.file_edited", "object": "/Plan.md"},
        {"kind": "nextcloud.transfer_requested", "object": "t9", "to": "sam"}]


def test_navidrome_playlist_changes():
    app = get_app("navidrome")
    before = {"playlists": {"p1": {"name": "Mix", "public": False, "comment": "", "tracks": ["a", "b", "c"]}}}
    after = {"playlists": {"p1": {"name": "Mix", "public": True, "comment": "", "tracks": ["c", "a", "d"]}}}
    assert app.commits(before, after) == [
        {"kind": "navidrome.playlist_public_changed", "object": "Mix", "public": True},
        {"kind": "navidrome.playlist_tracks_added", "object": "Mix", "song": "d"},
        {"kind": "navidrome.playlist_tracks_removed", "object": "Mix", "song": "b"},
        {"kind": "navidrome.playlist_reordered", "object": "Mix", "order": ["c", "a", "d"]}]


def test_shop_cart_that_became_an_order_is_one_change():
    app = get_app("shop")
    cart = {"lines": ["SKU-1||2"], "vouchers": [], "checkout": {"address": 1, "delivery": "", "gift": 0, "gift_message": ""}}
    before = {"carts": {"8": cart}, "orders": {}}
    after = {"carts": {}, "orders": {"3": {"reference": "ORDER3", "cart": "8", "state": 1, "total": "12.00"}}}
    assert app.commits(before, after) == [{"kind": "shop.order_placed", "object": "ORDER3", "total": "12.00"}]


def test_mail_reports_a_move_between_folders():
    app = importlib.reload(get_app("mail"))
    before = {"folders": ["INBOX", "Projects"], "mbox:INBOX": ["<m1>"], "mbox:Projects": []}
    after = {"folders": ["INBOX", "Projects"], "mbox:INBOX": [], "mbox:Projects": ["<m1>"]}
    assert app.commits(before, after) == [{"kind": "mail.moved", "object": "<m1>", "from": ["INBOX"], "to": ["Projects"]}]
