"""The environment service of the application images, run in this process and over HTTP with a small application."""
import importlib
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SERVICE = Path(__file__).resolve().parents[2] / "env-images/web/service"


@pytest.fixture
def service(monkeypatch):
    monkeypatch.syspath_prepend(str(SERVICE))
    monkeypatch.setitem(os.environ, "DUPLEXCUA_SERVICE_PORT", "0")
    for name in [n for n in sys.modules if n == "service" or n == "hooks" or n.startswith("hooks.")]:
        del sys.modules[name]
    module = importlib.import_module("service")
    killpg = os.killpg

    def as_on_linux(group, number):
        try:
            killpg(group, number)
        except PermissionError:  # macOS says this of a group whose processes have ended; the images are Linux
            raise ProcessLookupError from None

    monkeypatch.setattr(module.os, "killpg", as_on_linux)
    yield module
    for name in [n for n in sys.modules if n == "service" or n == "hooks" or n.startswith("hooks.")]:
        del sys.modules[name]


@pytest.fixture
def seeded(tmp_path):
    (tmp_path / "seed/data/sub").mkdir(parents=True)
    (tmp_path / "seed/ID").write_text("seed-1\n")
    (tmp_path / "seed/data/a.txt").write_text("seeded")
    (tmp_path / "seed/data/sub/b.txt").write_text("seeded too")
    os.utime(tmp_path / "seed/data/a.txt", (0, 0))
    (tmp_path / "live").mkdir()
    return {"DUPLEXCUA_SERVICE_SEED_ROOT": str(tmp_path / "seed"),
            "DUPLEXCUA_SERVICE_SEED_DIRS": f"data={tmp_path / 'live'}", "DUPLEXCUA_SERVICE_STOP_TIMEOUT": "2"}


SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def ask(server, path, method="GET", body=None, token=None):
    url = f"http://127.0.0.1:{server.server_address[1]}{path}"
    request = urllib.request.Request(url, method=method, data=body, headers={"X-FDCUA-Token": token} if token else {})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read()
            return response.status, data if "sqlite" in response.headers["Content-Type"] else json.loads(data)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def test_reset_over_http_restores_the_seed_and_restarts(service, seeded, tmp_path):
    db = tmp_path / "live.db"
    with sqlite3.connect(db) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE t AS SELECT 7 AS x")
    app = service.Service(SLEEP, {**seeded, "DUPLEXCUA_SERVICE_TOKEN": "t0", "DUPLEXCUA_SERVICE_SEED_MTIME": "1000",
                                  "DUPLEXCUA_SERVICE_SQLITE": f"/app-db={db}"})
    server = service.serve(app, 0)
    try:
        assert ask(server, "/status") == (403, {"error": "bad token", "env_api": "1"})
        status, answer = ask(server, "/status", token="t0")
        assert (status, answer["ready"], answer["running"], answer["seed"], answer["routes"]) == (
            200, False, False, "seed-1", ["/app-db"])
        live = tmp_path / "live"
        (live / "changed.txt").write_text("by the agent")
        status, answer = ask(server, "/reset", "POST", b'{"params": {"public_url": "http://x"}}', "t0")
        assert status == 200 and answer["outputs"] == {} and answer["env_api"] == "1"
        assert sorted(p.relative_to(live).as_posix() for p in live.rglob("*")) == ["a.txt", "sub", "sub/b.txt"]
        assert (live / "a.txt").stat().st_mtime == 1000 and (live / "sub/b.txt").stat().st_mtime > 1000
        first = app.child.pid
        assert ask(server, "/status", token="t0")[1]["ready"] is True
        assert ask(server, "/restore", "POST", token="t0")[0] == 500  # refused while the application runs
        ask(server, "/reset", "POST", token="t0")
        assert app.child.pid != first
        for body in (b"[1]", b'{"params": {"n": 1}}', b"{"):
            assert ask(server, "/reset", "POST", body, "t0")[0] == 400
        assert ask(server, "/nothing", token="t0")[0] == 404
        status, copy = ask(server, "/app-db", token="t0")
        (tmp_path / "copy.db").write_bytes(copy)
        with sqlite3.connect(tmp_path / "copy.db") as connection:
            assert connection.execute("SELECT x FROM t").fetchone() == (7,)
    finally:
        app.stop()
        server.shutdown()


def test_peers_before_followers_after_and_their_outputs(service, seeded):
    order = []

    def other(name, outputs):
        made = service.Service([], {})
        made.reset = lambda params: order.append((name, params)) or {"reset_s": 0, "outputs": outputs}
        return service.serve(made, 0)

    peer, follower = other("peer", {}), other("follower", {"api_token": "abc"})
    urls = [f"http://127.0.0.1:{s.server_address[1]}" for s in (peer, follower)]
    app = service.Service(SLEEP, {**seeded, "DUPLEXCUA_SERVICE_PEERS": urls[0], "DUPLEXCUA_SERVICE_FOLLOWERS": urls[1]})
    try:
        app.start()
        assert app.reset({"p": "1"})["outputs"] == {"api_token": "abc"}
        assert order == [("peer", {"p": "1"}), ("follower", {"p": "1"})]
    finally:
        app.stop()
        peer.shutdown()
        follower.shutdown()


def test_the_store_s_rewrite_rules_follow_the_public_host(service, tmp_path, monkeypatch):
    hook = importlib.import_module("hooks.store_files")
    rules = tmp_path / ".htaccess"
    rules.write_text("#Domain: old:1\nRewriteCond %{HTTP_HOST} ^old:1$\nRewriteRule ^(\\d)$ img/$1 [L]\n"
                     "RewriteCond %{HTTP_HOST} ^old:1$\n")
    monkeypatch.setenv("DUPLEXCUA_SERVICE_STORE_REWRITE_FILE", str(rules))
    monkeypatch.setenv("DUPLEXCUA_SERVICE_STORE_DOMAIN_VARIABLE", "SHOP_DOMAIN")
    monkeypatch.setenv("SHOP_DOMAIN", "10.0.0.1:27100")
    hook.after_restore(None)
    assert rules.read_text().count("RewriteCond %{HTTP_HOST} ^10.0.0.1:27100$\n") == 2 and "img/$1" in rules.read_text()
    monkeypatch.setenv("SHOP_DOMAIN", "bad host")
    with pytest.raises(ValueError, match="plain host"):
        hook.after_restore(None)


def test_app_passwords_are_issued_for_every_configured_account(service, monkeypatch, tmp_path):
    hook = importlib.import_module("hooks.nextcloud_tokens")
    monkeypatch.setenv("DUPLEXCUA_SERVICE_APP_PASSWORD_USERS", "a,b")
    answer = {"text": b'{"a": "1", "b": "2"}\n', "status": 0}
    asked = []

    def run(command, input, **options):
        asked.append((command[0], json.loads(input), options["user"]))
        return type("Done", (), {"returncode": answer["status"], "stdout": answer["text"], "stderr": b"no such user"})

    monkeypatch.setattr(hook.subprocess, "run", run)
    outputs = hook.after_start(None, {"user_password": "pw"})
    assert json.loads(outputs["app_passwords"]) == {"a": "1", "b": "2"} and "\n" not in outputs["app_passwords"]
    assert asked == [("php", {"users": ["a", "b"], "password": "pw", "name": "environment-check"}, 33)]
    answer["text"] = b'{"a": "1"}\n'
    with pytest.raises(RuntimeError, match="could not issue the app passwords"):
        hook.after_start(None, {"user_password": "pw"})
    with pytest.raises(ValueError, match="user_password"):
        hook.after_start(None, {})
