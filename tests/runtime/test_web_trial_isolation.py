"""Trials of the Web suite that share one process: nothing an application module holds outlives a reset.

Two consecutive trials of the same application run in this process against an invented application server
(``urllib.request.urlopen`` is replaced; nothing is sent anywhere). The reset between them does what a real
one does to credentials: the finance access token is issued anew, every Mattermost session ends. The second
trial must sign in again and send the requests a first trial sends.
"""
import asyncio
import contextlib
import importlib
import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from types import SimpleNamespace

import pytest

from duplexcua.envs.web import env as web_env
from duplexcua.envs.web import trial_state
from duplexcua.envs.web.apps import APP_NAMES, get_app
from duplexcua.envs.web.env import WebEnvironment, WebParts
from duplexcua.envs.web.profile import WebSettings
from duplexcua.envs.web.trial_state import PerTrial, close_trial, current, open_trial, per_trial

SETTINGS = WebSettings(sample_period_s=3600.0)  # samples are taken by the test only
SAMPLES = 2


# ------------------------------------------------------------------ the invented server
class Response:
    def __init__(self, body, headers=None):
        self._body, self.headers, self.status = json.dumps(body).encode(), dict(headers or {}), 200

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Server:
    """Answers the requests of one application's clients and records them as (method, path, credential)."""

    def __init__(self):
        self.requests, self.refused = [], []

    def urlopen(self, request, data=None, timeout=None):
        url = urllib.parse.urlsplit(request.full_url)
        credential = (request.get_header("Authorization") or "").removeprefix("Bearer ") or None
        body = json.loads(request.data) if request.data else None
        self.requests.append((request.get_method(), url.path, credential))
        try:
            return self.answer(request.get_method(), url.path, credential, body)
        except PermissionError as refusal:
            self.refused.append((request.get_method(), url.path, credential))
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {},
                                         io.BytesIO(json.dumps({"message": str(refusal)}).encode())) from None


class Firefly(Server):
    """The finance application: one access token is valid, the one issued by the last reset."""

    def __init__(self, token_file):
        super().__init__()
        self.token_file, self.issued = token_file, 0
        self.token = None

    def reset(self):
        self.issued += 1
        self.token = f"token-{self.issued}"
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(self.token + "\n")

    def answer(self, method, path, credential, body):
        if credential != self.token:
            raise PermissionError("Unauthenticated")
        return Response({"data": [], "meta": {"pagination": {"total_pages": 1}}})


class Mattermost(Server):
    """Mattermost: a login opens a session; a reset ends every session and restores users under new ids."""

    def __init__(self):
        super().__init__()
        self.sessions, self.logins, self.resets = set(), [], 0

    def reset(self):
        self.resets += 1
        self.sessions.clear()

    @property
    def jordan(self):
        return f"user-{self.resets}"

    def answer(self, method, path, credential, body):
        path = path.removeprefix("/api/v4")
        if (method, path) == ("POST", "/users/login"):
            token = f"session-{len(self.logins) + 1}"
            self.logins.append(body["login_id"])
            self.sessions.add(token)
            return Response({}, {"Token": token})
        if credential not in self.sessions:
            raise PermissionError("Invalid or expired session, please login again.")
        jordan = self.jordan
        channel = {"id": "town", "name": "town-square", "team_id": "team", "type": "O", "display_name": "Town Square",
                   "header": "", "delete_at": 0, "creator_id": jordan}
        answers = {
            "/users/username/jordan-lee": {"id": jordan},
            f"/users/{jordan}/teams": [{"id": "team", "name": "cedar"}],
            "/channels": [channel],
            f"/users/{jordan}/channels": [channel],
            f"/users/{jordan}/teams/team/channels/categories": {"categories": []},
            f"/users/{jordan}/teams/team/drafts": [],
            f"/users/{jordan}/preferences/flagged_post": [],
            "/channels/town/posts": {"order": [], "posts": {}},
            "/channels/town/members": [{"user_id": jordan}],
            "/users": [{"id": jordan, "username": "jordan-lee"}],
        }
        return Response(answers[path])


# ------------------------------------------------------------------ environment stand-ins
class Anything:
    """A page: every attribute is a method, every call can be awaited."""

    url = "http://app.test/start"

    def __getattr__(self, name):
        return self

    def __call__(self, *args, **kwargs):
        return self

    def __await__(self):
        return iter(())


class Browser:
    def __init__(self):
        self.page, self.gate, self.on_dialog = Anything(), asyncio.Lock(), None

    async def start(self):
        return self.page

    async def wait_loaded(self):
        return None

    async def close(self):
        return None


class Tools:
    start_url, start_text, click_fallback, specs, on_click_fallback = Anything.url, "", False, (), None

    @contextlib.asynccontextmanager
    async def session(self, browser, work_dir, app):
        yield self


class Provider:
    """Resets the invented server when an application is leased."""

    def __init__(self, server):
        self.server, self.leased = server, 0

    async def lease(self, apps):
        self.leased += 1
        self.server.reset()

        async def release():
            return None
        return SimpleNamespace(release=release, env_api="1", service_digest=None)


class Trace:
    def __init__(self):
        self.events = []

    def log(self, kind, **fields):
        self.events.append({"kind": kind, **fields})
        return self.events[-1]


def run_trial(app, server, out_dir, card_type="control"):
    """One trial as the runner drives the environment: reset, baseline, samples, close. Returns the digests
    read and the requests the server got."""
    card = {"app": app, "start_url": "http://localhost:1/", "type": card_type}
    first = len(server.requests)

    async def trial():
        environment = WebEnvironment(card, WebParts(get_app(app), Browser(), Tools(), None, None, Provider(server)),
                                     SETTINGS)
        trace = Trace()
        try:
            await environment.reset(str(out_dir))
            clock = SimpleNamespace(now=lambda: 0.0, raw=lambda: 0.0)
            environment.attach(trace, clock)
            for _ in range(SAMPLES):
                assert (await environment.sample_state()).ok
            await environment.sampler.stop()
        finally:
            await environment.close()
        return [e["digest"] for e in trace.events if e.get("baseline")] + [environment.sampler.latest]

    return asyncio.run(trial()), server.requests[first:]


def shape(requests):
    """How often each request was sent, whatever the credential and the restored user's id."""
    return Counter((method, re.sub(r"user-\d+", "user", path)) for method, path, _ in requests)


@pytest.fixture
def no_network(monkeypatch, tmp_path):
    """Clients talk to the server a test installs; the dataset and the work directory are empty ones."""
    def install(server):
        monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
        return server
    monkeypatch.setenv("DUPLEXCUA_DATA", str(tmp_path / "data"))
    monkeypatch.delenv("DUPLEXCUA_WEB_SEED_DIR", raising=False)
    return install


# ------------------------------------------------------------------ two trials, one process
def test_finance_reads_the_token_a_reset_issued(no_network, monkeypatch, tmp_path):
    monkeypatch.setenv("DUPLEXCUA_WEB_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("DUPLEXCUA_WEB_FINANCE_CONTROL_URL", "http://control.test")
    monkeypatch.delenv("DUPLEXCUA_WEB_FINANCE_DATA", raising=False)
    server = no_network(Firefly(tmp_path / "work/scratch/finance/jordan.token"))

    _, first = run_trial("finance", server, tmp_path / "one")
    _, second = run_trial("finance", server, tmp_path / "two")

    assert server.issued == 2 and not server.refused
    assert {credential for _, _, credential in first} == {"token-1"}
    assert {credential for _, _, credential in second} == {"token-2"}
    # the second trial sends what the first one sent (the order within a digest is up to the thread pool)
    assert shape(second) == shape(first) and len(first) == 7 * (1 + SAMPLES)


def test_mattermost_signs_in_again_after_a_reset(no_network, tmp_path):
    server = no_network(Mattermost())

    digests_one, first = run_trial("mattermost", server, tmp_path / "one")
    digests_two, second = run_trial("mattermost", server, tmp_path / "two")

    assert not server.refused
    # each trial: one login of the admin account and one of the test user (no reader token without a manifest)
    assert server.logins == ["fdbench-admin", "jordan-lee"] * 2
    assert shape(second) == shape(first)
    assert {c for _, _, c in first if c} == {"session-1", "session-2"}
    assert {c for _, _, c in second if c} == {"session-3", "session-4"}
    # the id -> username table is read again: the restored user has another id in this server
    for digest in digests_one + digests_two:
        assert digest["ch:town"]["members"] == ["jordan-lee"] and digest["ch:town"]["creator"] == "jordan-lee"
    # the table is read once per trial, by its first digest
    assert [r[:2] for r in first].count(("GET", "/api/v4/users")) == 1


@pytest.mark.parametrize("app, make", [("finance", "firefly"), ("mattermost", "mattermost")])
def test_a_client_kept_across_the_reset_is_refused(app, make, no_network, monkeypatch, tmp_path):
    """What the trial state prevents: with the first trial's clients still in use, the second trial fails."""
    monkeypatch.setenv("DUPLEXCUA_WEB_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("DUPLEXCUA_WEB_FINANCE_CONTROL_URL", "http://control.test")
    monkeypatch.delenv("DUPLEXCUA_WEB_FINANCE_DATA", raising=False)
    server = no_network(Firefly(tmp_path / "work/scratch/finance/jordan.token") if make == "firefly"
                        else Mattermost())
    monkeypatch.setattr(web_env, "open_trial", current)  # the reset no longer starts a new trial state
    monkeypatch.setattr(web_env, "close_trial", lambda state: None)
    try:
        run_trial(app, server, tmp_path / "one")
        with pytest.raises(Exception, match="HTTP 401"):
            run_trial(app, server, tmp_path / "two")
        assert server.refused
    finally:
        close_trial(current(app))


def test_environment_closes_its_trial_state_when_the_reset_fails(no_network, tmp_path):
    server = no_network(Mattermost())
    app = get_app("mattermost")

    class NoBrowser(Browser):
        async def start(self):
            raise RuntimeError("no browser")

    async def trial():
        environment = WebEnvironment({"app": "mattermost", "start_url": "http://localhost:1/", "type": "control"},
                                     WebParts(app, NoBrowser(), Tools(), None, None, Provider(server)), SETTINGS)
        try:
            with pytest.raises(RuntimeError, match="no browser"):
                await environment.reset(str(tmp_path))
            inside = app._api()
        finally:
            await environment.close()
        return inside

    inside = asyncio.run(trial())
    assert app._api() is not inside
    close_trial(current("mattermost"))


# ------------------------------------------------------------------ the trial state itself
def test_values_are_made_once_per_trial_and_released_with_it():
    made, released = [], []
    slot = per_trial("notes", lambda: made.append(object()) or made[-1], released.append)
    table = per_trial("notes", dict)

    state = open_trial("notes")
    assert slot() is slot() is made[0] and table() is table() == {}
    table()["seen"] = 1
    again = open_trial("notes")  # the next trial of the application: nothing is left of the first
    assert released == [made[0]] and slot() is made[1] and table() == {}
    close_trial(state)  # closing a trial that is no longer the current one releases nothing else
    assert released == [made[0]] and slot() is made[1]
    close_trial(again)
    assert released == made[:2]
    assert slot() is made[2] and slot() is made[2]  # without an open trial: kept until one opens
    open_trial("board")  # trials of other applications do not touch it
    assert slot() is made[2]
    close_trial(open_trial("notes"))
    close_trial(current("board"))
    assert released == made and not {"notes", "board"} & set(trial_state._open)


def test_a_failing_release_does_not_keep_the_others():
    released = []
    first = per_trial("notes", lambda: "first", released.append)
    broken = per_trial("notes", lambda: "broken", lambda value: 1 / 0)
    state = open_trial("notes")
    assert (first(), broken()) == ("first", "broken")
    close_trial(state)
    assert released == ["first"]


@pytest.mark.parametrize("name", APP_NAMES)
def test_every_per_trial_value_of_an_application_is_renewed(name, monkeypatch, tmp_path):
    """Each value an application module declares belongs to that application's trial state and is made anew
    for the next trial."""
    monkeypatch.setenv("DUPLEXCUA_DATA", str(tmp_path))
    monkeypatch.delenv("DUPLEXCUA_WEB_SEED_DIR", raising=False)
    manifest = tmp_path / "env/web/seed" / name / "seed_manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"jordan_reader_token": "reader"}))
    module = importlib.import_module(f"duplexcua.envs.web.apps.{name}")
    slots = {key: value for key, value in vars(module).items() if isinstance(value, PerTrial)}
    assert all(slot.app == name for slot in slots.values()), "a value registered under another application's name"
    made = Counter()
    for key, slot in slots.items():
        monkeypatch.setattr(slot, "factory", lambda key=key, factory=slot.factory: (made.update([key]), factory())[1])
    state = open_trial(name)
    try:
        for trial in (1, 2):
            for _ in range(2):
                for slot in slots.values():
                    slot()
            assert made == Counter({key: trial for key in slots}), "a value outlived its trial"
            state = open_trial(name)
    finally:
        close_trial(state)
    assert name not in trial_state._open


# ------------------------------------------------------------------ a browser that does not start
def test_a_browser_start_timeout_is_not_tried_again():
    """As in the code this was ported from: Playwright's timeout is not the built-in ``TimeoutError``, so a
    browser that does not start before the trial clock is a failure of the benchmark's side, not an invalid
    attempt."""
    from playwright.async_api import TimeoutError as BrowserTimeout

    from duplexcua.runner.batch import _exception_result

    result = _exception_result(BrowserTimeout("BrowserType.launch_persistent_context: Timeout 180000ms exceeded."))
    assert (result.outcome, result.client_error) == ("invalid", True)
    assert not _exception_result(TimeoutError("timed out")).client_error
