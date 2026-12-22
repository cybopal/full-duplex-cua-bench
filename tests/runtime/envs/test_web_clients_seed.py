"""Seed manifests and credentials: a deployment's own files come first, then the dataset. Invented data only."""
import importlib
import json

import pytest

from duplexcua.envs.web.clients import finance, gitea, mattermost, nextcloud, openwebui, seed


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


@pytest.fixture
def roots(tmp_path, monkeypatch):
    """(dataset directory, deployment seed directory), both empty."""
    monkeypatch.setenv("DUPLEXCUA_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("DUPLEXCUA_WEB_SEED_DIR", str(tmp_path / "deployment"))
    return tmp_path / "data", tmp_path / "deployment"


def test_manifest_comes_from_the_deployment_then_the_dataset(roots):
    data, deployment = roots
    with pytest.raises(FileNotFoundError):
        seed.load_manifest("gitea")
    in_dataset = write(data / "env/web/seed/gitea/seed_manifest.json", {"from": "dataset"})
    assert seed.load_manifest("gitea") == {"from": "dataset"}
    assert seed.manifest_path("gitea") == gitea.MANIFEST_PATH == str(in_dataset)
    supplied = write(deployment / "gitea/seed_manifest.json", {"from": "deployment"})
    assert seed.load_manifest("gitea") == {"from": "deployment"}
    assert gitea.MANIFEST_PATH == str(supplied)
    assert seed.deployment_file("gitea", "other.json") is None


def test_manifest_path_without_any_file_points_into_the_dataset(roots, monkeypatch):
    data, _ = roots
    monkeypatch.delenv("DUPLEXCUA_WEB_SEED_DIR")
    assert seed.manifest_path("moodle") == str(data / "env/web/seed/moodle/seed_manifest.json")
    with pytest.raises(AttributeError):
        gitea.NO_SUCH_NAME


def test_client_manifest_functions(roots):
    data, _ = roots
    write(data / "env/web/seed/openwebui/seed_manifest.json", {"chats": {"first": "c-1"}})
    write(data / "env/web/seed/finance/seed_manifest.json", {"journals": {}})
    assert openwebui.manifest() == {"chats": {"first": "c-1"}}
    assert finance.load_manifest() == {"journals": {}}
    elsewhere = write(data / "elsewhere.json", {"journals": {"1": {}}})
    assert finance.load_manifest(str(elsewhere)) == {"journals": {"1": {}}}


def test_mattermost_reader_uses_the_manifest_token_or_the_password(roots):
    _, deployment = roots
    by_password = mattermost.jordan_reader("http://h")
    assert (by_password.login, by_password.password, by_password.token) == (mattermost.USER, mattermost.USER_PASSWORD, None)
    write(deployment / "mattermost/seed_manifest.json", {"jordan_reader_token": "tok-123"})
    by_token = mattermost.jordan_reader("http://h")
    assert (by_token.password, by_token.token, by_token.base_url) == (None, "tok-123", "http://h")


def test_nextcloud_prefers_the_app_password_of_the_manifest(roots):
    data, _ = roots
    assert nextcloud.app_passwords() == {}
    assert nextcloud.Client("sam").password == nextcloud.USER_PASSWORD
    assert nextcloud.Client(nextcloud.ADMIN_USER).password == nextcloud.ADMIN_PASSWORD
    write(data / "env/web/seed/nextcloud/seed_manifest.json", {"app_passwords": {"sam": "app-pass"}})
    assert nextcloud.Client("sam").password == "app-pass"
    assert nextcloud.Client("sam", "given").password == "given"


def test_finance_token_lookup(roots, tmp_path, monkeypatch):
    _, deployment = roots
    monkeypatch.setenv("DUPLEXCUA_WEB_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.delenv("DUPLEXCUA_WEB_FINANCE_DATA", raising=False)
    monkeypatch.delenv("DUPLEXCUA_WEB_FINANCE_CONTROL_URL", raising=False)
    client = importlib.reload(finance)
    try:
        assert client.TOKEN_PATH == str(tmp_path / "work/finance/keys/jordan.token")
        with pytest.raises(FileNotFoundError):
            client.read_token()
        write(tmp_path / "work/finance/keys/jordan.token", "local-token\n")
        assert client.read_token() == "local-token"
        write(deployment / "finance/keys/jordan.token", "deployment-token\n")
        assert client.read_token() == "deployment-token"
        write(tmp_path / "work/scratch/finance/jordan.token", "reset-token\n")
        assert client.read_token() == "deployment-token"  # the reset's token counts only with a control service
        monkeypatch.setenv("DUPLEXCUA_WEB_FINANCE_CONTROL_URL", "http://control")
        assert client.read_token() == "reset-token"
        assert client.read_token(str(write(tmp_path / "other.token", "explicit"))) == "explicit"
    finally:
        monkeypatch.undo()
        importlib.reload(finance)


def test_nextcloud_reader_uses_the_app_passwords_of_the_last_reset(roots, monkeypatch, tmp_path):
    data, _ = roots
    monkeypatch.setenv("DUPLEXCUA_WEB_WORK_DIR", str(tmp_path / "work"))
    assert nextcloud.Client("alex", base_url="http://h").password == nextcloud.USER_PASSWORD
    write(data / "env/web/seed/nextcloud/seed_manifest.json", {"app_passwords": {"alex": "from-the-seed"}})
    assert nextcloud.Client("alex", base_url="http://h").password == "from-the-seed"
    write(tmp_path / "work/scratch/nextcloud/app_passwords.json", {"alex": "issued-1"})
    assert nextcloud.Client("alex", base_url="http://h").password == "issued-1"
    write(tmp_path / "work/scratch/nextcloud/app_passwords.json", {"alex": "issued-2"})  # by the next reset
    assert nextcloud.Client("alex", base_url="http://h").password == "issued-2"
