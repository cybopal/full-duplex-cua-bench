"""Application origins and the mapping of card URLs."""
import importlib
import os

from duplexcua.envs.web import urls


def test_task_url_replaces_only_the_canonical_origin():
    base = urls.app_url("gitea")
    assert base == f"http://{urls.APP_HOST}:{urls.DEFAULT_PORTS['gitea']}"
    assert urls.task_url("gitea", "http://localhost:13000") == base
    assert urls.task_url("gitea", "http://localhost:13000/a/b?c=1#d") == base + "/a/b?c=1#d"
    assert urls.task_url("gitea", "http://localhost:13000?c=1") == base + "?c=1"
    assert urls.task_url("gitea", "http://localhost:13000#d") == base + "#d"
    assert urls.task_url("gitea", "http://localhost:130001/a") == "http://localhost:130001/a"
    assert urls.task_url("gitea", "http://example.org/a") == "http://example.org/a"


def test_ports_and_client_origins_follow_the_environment(monkeypatch):
    monkeypatch.setenv("DUPLEXCUA_WEB_SHOP_PORT", "4100")
    assert urls.app_port("shop") == 4100 and urls.app_url("shop") == f"http://{urls.APP_HOST}:4100"
    assert urls.task_url("shop", "http://localhost:17700/cart") == f"http://{urls.APP_HOST}:4100/cart"
    assert urls.service_url("shop") == urls.app_url("shop")
    assert urls.service_host("shop") == urls.APP_HOST
    monkeypatch.setenv("DUPLEXCUA_WEB_SHOP_URL", "http://shop.internal:8080/")
    monkeypatch.setenv("DUPLEXCUA_WEB_SHOP_HOST", "db.internal")
    assert urls.service_url("shop") == "http://shop.internal:8080"
    assert urls.service_host("shop") == "db.internal"


def test_host_is_read_at_import_and_nothing_is_written_to_the_environment(monkeypatch):
    monkeypatch.setenv("DUPLEXCUA_WEB_APP_HOST", "apps.internal")
    before = dict(os.environ)
    try:
        importlib.reload(urls)
        assert urls.APP_HOST == "apps.internal" and urls.app_url("news") == "http://apps.internal:19500"
        assert dict(os.environ) == before
    finally:
        monkeypatch.undo()
        importlib.reload(urls)
