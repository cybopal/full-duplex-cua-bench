"""The environment package (lock file and image archive), deployment through a scripted ``docker``, the
deployment record, and the ``env`` commands. Images, applications and compose files are invented."""
import hashlib
import io
import json
import os
import stat
import subprocess
import socket
import tarfile
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from duplexcua.cli import env as E
from duplexcua.cli.errors import UserError
from duplexcua.cli.main import main
from duplexcua.envs.web import deployment as D
from duplexcua.envs.web import package as P
from duplexcua.envs.web import suite as S

APPS = {"notes": ["DUPLEXCUA_IMAGE_NOTES", "DUPLEXCUA_IMAGE_NOTES_DB"], "board": ["DUPLEXCUA_IMAGE_BOARD"]}
BROWSER = "DUPLEXCUA_IMAGE_BROWSER"
SERVICE = "a" * 64


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def blob(document) -> tuple[str, bytes]:
    data = json.dumps(document).encode()
    return sha(data), data


def write_archive(path: Path, names, architecture="amd64", tags=None) -> dict:
    """A ``docker image save`` archive with one single-layer image per name; returns ``{name: [digest, id]}``."""
    pins, blobs, legacy, index = {}, {}, [], []
    for name in names:
        config_id, config = blob({"os": "linux", "architecture": architecture, "config": {"Labels": {"n": name}}})
        digest, manifest = blob({"config": {"digest": config_id}, "layers": []})
        blobs.update({config_id: config, digest: manifest})
        legacy.append({"Config": "blobs/sha256/" + config_id[7:], "RepoTags": tags})
        index.append({"digest": digest})
        pins[name] = [digest, config_id]
    files = {"manifest.json": json.dumps(legacy).encode(), "index.json": json.dumps({"manifests": index}).encode(),
             **{"blobs/sha256/" + key[7:]: data for key, data in blobs.items()}}
    with tarfile.open(path, "w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return pins


def write_compose(root: Path) -> None:
    for app, variables in APPS.items():
        path = D.compose_path(root, app)
        path.parent.mkdir(parents=True)
        path.write_text("services:\n" + "".join(
            f"  s{i}:\n    image: ${{{name}:-{name.lower()}:dev}}\n" for i, name in enumerate(variables)))


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A package in the current layout, with two invented applications."""
    monkeypatch.setattr(D, "COMPOSE_FILE_COUNT", len(APPS))
    monkeypatch.setattr(D, "IMAGE_VARIABLE_COUNT", 3)
    monkeypatch.setenv("DUPLEXCUA_ENV_DIR", str(tmp_path / "env"))
    root = tmp_path / "package"
    root.mkdir()
    write_compose(root / "compose")
    pins = write_archive(root / "images.tar", [name for names in APPS.values() for name in names] + [BROWSER])
    lock = {"format": 1, "suite": "web", "env_api": "1", "service_sha256": SERVICE, "apps": sorted(APPS),
            "browser": BROWSER, "images": pins, "images_sha256": P.file_sha256(root / "images.tar"),
            "params": {"notes": {"marker": "/tmp/marker"}}}
    (root / "ENV_PACKAGE.json").write_text(json.dumps(lock))
    return root


def relock(root: Path, **changes) -> None:
    lock = json.loads((root / "ENV_PACKAGE.json").read_text())
    lock.update(changes)
    (root / "ENV_PACKAGE.json").write_text(json.dumps({k: v for k, v in lock.items() if v is not None}))


# ------------------------------------------------------------------------------------------- the package
def test_a_complete_package_verifies(package):
    opened = P.open_package(package)
    P.verify_package(opened, ["notes"])
    assert opened.layout == "package" and opened.apps == ("board", "notes") and opened.provision == ()
    identity = opened.identity()
    assert identity["env_api"] == "1" and identity["service_sha256"] == "a" * 64
    assert identity["images_sha256"] == P.file_sha256(package / "images.tar") and len(identity["lock_sha256"]) == 64
    assert set(P.app_images(opened, ["notes"])) == {*APPS["notes"], BROWSER}


def test_a_changed_archive_or_lock_is_refused(package, tmp_path):
    opened = P.open_package(package)
    with pytest.raises(P.PackageError, match="does not contain: wiki"):
        P.verify_package(opened, ["wiki"])
    with open(package / "images.tar", "ab") as handle:
        handle.write(b"\0" * 512)
    with pytest.raises(P.PackageError, match="does not match the checksum"):
        P.verify_package(opened)
    P.verify_package(opened, archive=False)  # the lock file alone is still consistent
    # an archive with one image more than the lock file pins
    write_archive(package / "images.tar", [n for names in APPS.values() for n in names] + [BROWSER, "EXTRA"])
    relock(package, images_sha256=P.file_sha256(package / "images.tar"))
    with pytest.raises(P.PackageError, match="images the lock file does not pin"):
        P.verify_package(P.open_package(package))
    (package / "images.tar").unlink()
    with pytest.raises(P.PackageError, match="is missing"):
        P.verify_package(P.open_package(package))


@pytest.mark.parametrize("build, message", [
    (dict(architecture="arm64"), "not linux/amd64"),
    (dict(tags=["notes:latest"]), "carries tags"),
])
def test_archives_of_the_wrong_kind_are_refused(tmp_path, build, message):
    write_archive(tmp_path / "images.tar", ["A"], **build)
    with pytest.raises(P.PackageError, match=message):
        P.archive_ids(tmp_path / "images.tar")
    (tmp_path / "junk.tar").write_bytes(b"not a tar file")
    with pytest.raises(P.PackageError, match="not a readable image archive"):
        P.archive_ids(tmp_path / "junk.tar")


@pytest.mark.parametrize("changes, message", [
    (dict(env_api=None), "interface version"),
    (dict(service_sha256="short"), "content hash"),
    (dict(format=9), "unsupported package format"),
    (dict(apps=["notes"]), "exactly the images of its applications"),
    (dict(apps=["notes", "wiki"]), "unknown application"),
    (dict(images_sha256=None), "images_sha256"),
    (dict(browser=None), "exactly the images of its applications"),
    (dict(browser="DUPLEXCUA_IMAGE_BOARD"), "'browser' must name a pinned image"),
    (dict(provision={"wiki": {}}), "'provision' must map applications"),
    (dict(provision={"board": {"recipe_sha256": "0", "files": {}, "images": ["DUPLEXCUA_IMAGE_NOTES"]}}),
     "invalid 'provision' entry for board"),
])
def test_lock_files_that_are_refused(package, changes, message):
    relock(package, **changes)
    with pytest.raises(P.PackageError, match=message):
        P.open_package(package)


def test_the_earlier_bundle_layout_is_refused_with_the_way_out(package):
    (package / "ENV_PACKAGE.json").rename(package / "BROWSER_IMAGES.json")
    with pytest.raises(P.PackageError, match="earlier layout.*duplexcua env pull web"):
        P.open_package(package)
    with pytest.raises(P.PackageError, match="not an environment package"):
        P.open_package(package / "compose")


# ------------------------------------------------------------------------------------------- a scripted docker
class Docker:
    """Answers the ``docker`` commands of a deployment. ``loaded`` are the image ids the daemon has."""

    def __init__(self, package: Path, fail_up: str | None = None):
        self.lock = json.loads((package / "ENV_PACKAGE.json").read_text())
        self.loaded: set[str] = set()
        self.calls: list[list[str]] = []
        self.up: dict[str, dict] = {}  # project -> environment it was started with
        self.fail_up = fail_up
        self.security = ["name=seccomp"]
        self.names: dict[str, str] = {}  # local image name -> image id
        self.browsers: dict[str, list[str]] = {}  # label filter -> containers
        self.removed: list[str] = []
        self.engine = "29.1.0"

    def __call__(self, args, env=None, capture=False):
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["docker", "version"]:
            return self.engine + "\n"
        if args[:3] == ["docker", "network", "inspect"]:
            return json.dumps([{"IPAM": {"Config": [{"Gateway": "10.0.0.1"}]}}])
        if args[:3] == ["docker", "image", "inspect"]:
            assert set(args[3:]) <= self.loaded  # Docker reports a missing image as an error on the terminal
            return json.dumps([{"Id": i, "Os": "linux", "Architecture": "amd64"} for i in args[3:]])
        if args[:3] == ["docker", "image", "ls"] and "--format" in args:
            return "\n".join(sorted(self.names))
        if args[:3] == ["docker", "image", "ls"]:
            return "\n".join(sorted(self.loaded))
        if args[:3] == ["docker", "image", "tag"]:
            assert args[3] in self.loaded
            self.names[args[4]] = args[3]
            return ""
        if args[:3] == ["docker", "image", "load"]:
            self.loaded.update(pair[1] for pair in self.lock["images"].values())
            return ""
        if args[:2] == ["docker", "ps"]:
            return "\n".join(self.browsers.get(args[args.index("--filter") + 1], []))
        if args[:3] == ["docker", "rm", "--force"]:
            self.removed += args[4:]
            return ""
        if args[:2] == ["docker", "compose"]:
            project, action = args[3], next(a for a in args if a in ("config", "up", "ps", "down"))
            app = project.split("-")[2]
            port = int((env or {}).get(f"DUPLEXCUA_ENV_{app.upper()}_PORT", 0))
            if action == "config":
                return json.dumps({"services": {f"s{i}": {"ports": [{"published": port + 2 * i, "target": 80}]}
                                                for i in range(len(APPS[app]))}, "networks": {"default": {}}})
            if action == "up":
                if app == self.fail_up:
                    raise subprocess.CalledProcessError(1, args)
                self.up[project] = dict(env)
            elif action == "ps":
                return "\n".join(f"{project}-c{i}" for i in range(len(APPS[app])))
            elif action == "down":
                self.up.pop(project, None)
            return ""
        if args[:2] == ["docker", "info"]:
            return json.dumps(self.security)
        if args[:2] == ["docker", "inspect"]:
            project = args[2].rsplit("-c", 1)[0]
            app = project.split("-")[2]
            return json.dumps([{"Mounts": [], "Config": {"Image": name}, "Image": self.up[project][name]}
                               for name in APPS[app]])
        raise AssertionError(f"unexpected command {args}")


def no_wait(url, token):
    assert token and url.startswith("http://127.0.0.1:")
    return {"ready": True, "env_api": "1", "service_digest": SERVICE}


def test_env_pull_up_status_down(package, capsys):
    docker = Docker(package)
    info = E.pull("web", source=str(package), log=lambda line: None)
    assert info["verified"] and info["apps"] == ["board", "notes"] and info["env_api"] == "1"
    state = E.up("web", apps="notes,board", base_port=30000, run=docker, wait=no_wait, log=lambda line: None)
    assert state["apps"] == {"notes": "http://10.0.0.1:30000", "board": "http://10.0.0.1:30010"}
    assert ["docker", "image", "load", "-i", str(package / "images.tar")] in docker.calls and len(docker.up) == 2
    record_path = S.suite_dir() / "deployment.json"
    assert stat.S_IMODE(record_path.stat().st_mode) == 0o600
    deployment = S.load_deployment()
    assert deployment.apps == ("notes", "board") and deployment.package["env_api"] == "1"
    notes = deployment.deployed.endpoints["notes"]
    assert notes.control_url == "http://10.0.0.1:30002" and notes.project.startswith("duplexcua-run-notes-")
    assert notes.params["marker"] == "/tmp/marker" and notes.params["db_port"] == "30001"
    opened = P.open_package(package)
    assert deployment.identity() == {"package": opened.identity()}
    assert deployment.browser_image == opened.images[BROWSER][1]
    assert deployment.app_images("board") == {name: opened.images[name][1] for name in APPS["board"]}
    env = deployment.deployed.environment()
    assert env["DUPLEXCUA_WEB_APP_HOST"] == "10.0.0.1" and env["DUPLEXCUA_WEB_NOTES_PORT"] == "30000"
    assert deployment.work_dir == S.suite_dir() / "work" and len(env["DUPLEXCUA_WEB_CONTROL_TOKEN"]) == 64
    with pytest.raises(S.DeploymentError, match="already recorded"):
        E.up("web", run=docker, wait=no_wait)
    info = E.status("web", probe=lambda url, token: {"ready": url.endswith("30002"), "env_api": "1"})
    assert info["deployment"]["apps"]["notes"]["state"] == "ready"
    assert info["deployment"]["apps"]["board"]["state"] == "not ready"
    assert "notes  ready" in E.format_status(info) and str(package) in E.format_status(info)
    # the images were loaded once; a second deployment finds them. Browsers of killed trials go with it
    docker.browsers[f"label=org.duplexcua.browser-of={deployment.work_dir}"] = ["c1", "c2"]
    assert E.down("web", run=docker) == ["notes", "board"] and docker.up == {} and not record_path.exists()
    assert docker.removed == ["c1", "c2"]
    docker.browsers.clear()
    assert E.down("web", run=docker) == []
    docker.calls.clear()
    E.up("web", apps="board", run=docker, wait=no_wait, verify=False, log=lambda line: None)
    assert not any(call[:3] == ["docker", "image", "load"] for call in docker.calls)
    assert main(["env", "status", "web", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["deployment"]["apps"]["board"]["state"] == "unreachable"


def test_a_failed_start_leaves_nothing_running_or_recorded(package):
    E.pull("web", source=str(package), verify=False, log=lambda line: None)
    docker = Docker(package, fail_up="board")
    with pytest.raises(UserError, match="Docker command failed"):
        E.up("web", apps="notes,board", run=docker, wait=no_wait)
    assert docker.up == {} and S.load_deployment() is None
    downs = [call for call in docker.calls if "down" in call]
    assert len(downs) == 2 and all("--volumes" in call for call in downs)


def test_images_built_from_another_service_are_not_deployed(package):
    E.pull("web", source=str(package), verify=False, log=lambda line: None)
    docker = Docker(package)
    with pytest.raises(UserError, match="another version of the environment service"):
        E.up("web", apps="notes", run=docker, wait=lambda url, token: {"env_api": "1", "service_digest": "b" * 64})
    assert docker.up == {} and S.load_deployment() is None


def test_commands_that_cannot_work_say_what_to_do(package, capsys):
    assert main(["env", "up", "macos"]) == 2 and "env pull macos" in capsys.readouterr().err
    assert main(["env", "status", "web"]) == 0 and "Package: none" in capsys.readouterr().out
    assert main(["env", "reset", "web"]) == 2 and "duplexcua env up web" in capsys.readouterr().err
    assert main(["env", "pull", "web", "--from", str(package / "compose")]) == 2
    assert "not an environment package" in capsys.readouterr().err
    E.pull("web", source=str(package), verify=False, log=lambda line: None)
    with pytest.raises(UserError, match="unknown or repeated"):
        E.up("web", apps="wiki", run=Docker(package), wait=no_wait)
    with pytest.raises(UserError, match="not an IPv4 network"):
        E.up("web", subnet="ten", run=Docker(package), wait=no_wait)
    with pytest.raises(P.PackageError, match="--local-image names image variable"):
        E.up("web", apps="board", local_images=["DUPLEXCUA_IMAGE_NOTES=sha256:" + "0" * 64], run=Docker(package), wait=no_wait)


def test_an_application_shipped_empty_is_installed_once_and_deployed_from_local_images(package, monkeypatch):
    relock(package, provision={"board": {"recipe_sha256": "0" * 64, "files": {}, "images": APPS["board"]}})
    opened, docker = P.open_package(package), Docker(package)
    with pytest.raises(P.PackageError, match="board is shipped as an empty runtime and was not installed"):
        P.ensure_images(opened, ["board"], docker)
    assert set(P.ensure_images(opened, ["notes"], docker)) == {*APPS["notes"], BROWSER}  # others are unaffected
    # every package image Docker has gets a local name once, so that `docker image prune` leaves it alone
    assert len(docker.names) == len(docker.lock["images"]) and all(
        name.startswith("duplexcua-web-") and name.endswith(":" + image[7:19]) for name, image in docker.names.items())
    tagged = sum(call[:3] == ["docker", "image", "tag"] for call in docker.calls)
    P.ensure_images(opened, ["notes"], docker)
    assert sum(call[:3] == ["docker", "image", "tag"] for call in docker.calls) == tagged
    local, asked = "sha256:" + "c" * 64, []
    docker.loaded.add(local)

    def provision(package, app, receipts, run):
        asked.append((app, receipts))
        return {"DUPLEXCUA_IMAGE_BOARD": local}

    monkeypatch.setattr("duplexcua.envs.web.provision.provision", provision)
    E.pull("web", source=str(package), log=lambda line: None)
    E.up("web", apps="notes", run=docker, wait=no_wait, log=lambda line: None)
    assert asked == []
    E.down("web", run=docker)
    E.up("web", apps="board", run=docker, wait=no_wait, log=lambda line: None)
    deployment = S.load_deployment()
    assert asked == [("board", S.suite_dir() / "provision")]
    assert deployment.app_images("board") == {"DUPLEXCUA_IMAGE_BOARD": local}
    assert "local_images" not in deployment.identity()  # the package's own way, not the user's choice
    E.down("web", run=docker)
    E.up("web", apps="board", local_images=[f"DUPLEXCUA_IMAGE_BOARD={local}"], run=docker, wait=no_wait,
         log=lambda line: None)
    assert len(asked) == 1 and S.load_deployment().identity()["local_images"] == {"DUPLEXCUA_IMAGE_BOARD": local}


def test_a_pulled_package_is_downloaded_and_checked(package, tmp_path):
    (package / "third_party" / "wiki").mkdir(parents=True)
    (package / "third_party" / "wiki" / "NOTICE").write_text("notice")
    (package / E.SOURCE_ARCHIVE).write_text("sources")
    (package / "extra.bin").write_text("a listed file that running does not need")
    lines = [f"{P.file_sha256(p)}  {p.relative_to(package).as_posix()}" for p in sorted(package.rglob("*"))
             if p.is_file() and p.name != E.SOURCE_ARCHIVE]
    (package / "SHA256SUMS").write_text("\n".join(lines) + "\n")

    class Hub:
        def download(self, repo_id, revision, destination, only=None):
            for path in package.rglob("*"):
                if path.is_file() and any(fnmatchcase(path.relative_to(package).as_posix(), p) for p in only):
                    target = destination / path.relative_to(package)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(path.read_bytes())
            self.asked = (repo_id, revision)
            return "c0ffee"

    hub = Hub()
    info = E.pull("web", revision="v1", hub=hub, log=lambda line: None)
    assert hub.asked == (E.ENV_REPOS["web"], "v1") and info["root"] == str(S.suite_dir() / "package")
    assert S.registered_package().root == (S.suite_dir() / "package").resolve()
    pointer = json.loads((S.suite_dir() / "package.json").read_text())
    assert pointer["source"] == {"source": "hub", "repo": E.ENV_REPOS["web"], "revision": "v1", "commit": "c0ffee",
                                 "verified": True}


    root = S.suite_dir() / "package"
    assert (root / "third_party/wiki/NOTICE").is_file() and not (root / "extra.bin").exists()
    assert not (root / E.SOURCE_ARCHIVE).exists()  # 13 GB that running does not need
    E.pull("web", hub=hub, with_sources=True, log=lambda line: None)
    assert (root / E.SOURCE_ARCHIVE).read_text() == "sources"
    assert hub.asked == (E.ENV_REPOS["web"], E.WEB_REVISION)
    assert len(E.WEB_REVISION) == 40
    identity = S.registered_package().identity()
    assert identity["hub_commit"] == "c0ffee"
    path = next((root / "compose").glob("*/docker-compose.yml"))
    path.write_text(path.read_text() + "\n")
    assert S.registered_package().identity()["compose_sha256"] != identity["compose_sha256"]
    E.pull("web", revision="main", hub=hub, log=lambda line: None)
    assert hub.asked[1] == "main"
    with pytest.raises(UserError, match="cannot be combined with --from"):
        E.pull("web", source=str(package), with_sources=True)
    # a file the runtime needs is still checked
    (package / "third_party/wiki/NOTICE").write_text("changed")
    with pytest.raises(UserError, match="0 file\\(s\\) missing and 1 changed.*\n.*duplexcua env pull web"):
        E.pull("web", hub=hub, log=lambda line: None)


def test_what_would_make_a_deployment_fail_is_found_first(package):
    E.pull("web", source=str(package), verify=False, log=lambda line: None)
    compose = package / "compose/board/docker-compose.yml"
    compose.write_text(compose.read_text() + '    ports:\n      - "127.0.0.1:${DUPLEXCUA_ENV_BOARD_CONTROL_PORT:-1}:8877"\n')
    docker = Docker(package)
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(UserError, match=f"port {port}, which board needs, is already in use") as error:
            E.up("web", apps="board", base_port=port - 2, run=docker, wait=no_wait)
    assert "duplexcua env up web --base-port " in str(error.value)

    def no_docker(args, env=None, capture=False):
        raise FileNotFoundError("docker")

    with pytest.raises(UserError, match="Docker cannot be reached(.|\n)*docker version"):
        E.up("web", run=no_docker, wait=no_wait)
    assert not any("up" in call or "load" in call for call in docker.calls) and S.load_deployment() is None


# ------------------------------------------------------------------------------------------- the runtime
RUNTIME_SCRIPT = """
import json, sys
from pathlib import Path
from types import SimpleNamespace
from duplexcua.envs.web import deployment as D, suite as S
from duplexcua.envs.web.reset_plans import AppEndpoint
endpoints = {"mastodon": AppEndpoint("mastodon", "http://10.0.0.1:1", "http://10.0.0.1:3", "p", {}),
             "news": AppEndpoint("news", "http://10.0.0.1:11", "http://10.0.0.1:13", "q", {"site_name": "Mine", "port": "11"})}
deployment = S.Deployment(D.Deployed(endpoints, "tok", "10.0.0.1", images={"B": "sha256:1"}),
                          {"env_api": "1", "service_sha256": "ab"}, Path(sys.argv[1]), browser_variable="B")
runtime = S.WebRuntime(deployment)
from duplexcua.envs.web import urls
from duplexcua.envs.web.clients import mastodon
try:
    runtime.check([{"app": "gitea"}])
    missing = None
except S.DeploymentError as exc:
    missing = str(exc)
policy = SimpleNamespace(screenshots="hash_only")
contained = runtime.environment({"app": "news", "type": "control"}, policy)
import os
os.environ["DUPLEXCUA_WEB_CHROME"] = "/opt/chromium"
on_host = S.WebRuntime(deployment).environment({"app": "news", "type": "control"}, policy)
environments = [[type(e).__name__, type(e.parts.browser).__name__, type(e.parts.tools).__name__,
                 e.settings.screenshots, e.identity["browser"]] for e in (contained, on_host)]
os.environ["DUPLEXCUA_WEB_APP_HOST"] = "10.9.9.9"
try:
    S.activate(deployment)
    late = None
except S.DeploymentError as exc:
    late = str(exc)
print(json.dumps({"token": bool(runtime.provider.endpoints["mastodon"].params["ready_token"]),
                  "site": runtime.provider.endpoints["news"].params["site_name"], "host": urls.APP_HOST,
                  "news": urls.app_url("news"), "client": mastodon.BASE_URL, "control": runtime.provider.token,
                  "api": runtime.provider.expected_env_api, "apps": runtime.apps({"app": "news"}),
                  "digest": runtime.provider.expected_service_digest,
                  "missing": missing, "late": late, "environments": environments}))
"""


def test_a_runtime_describes_the_deployment_to_the_application_modules(tmp_path):
    """In a process of its own: the application modules read their addresses when they are imported."""
    import sys

    env = {k: v for k, v in os.environ.items() if not k.startswith("DUPLEXCUA_WEB_")}
    done = subprocess.run([sys.executable, "-c", RUNTIME_SCRIPT, str(tmp_path / "work")], env=env,
                          capture_output=True, text=True, check=True, cwd=Path(__file__).resolve().parents[2])
    out = json.loads(done.stdout.splitlines()[-1])
    assert out["token"] is True and out["site"] == "Mine"  # seeded facts are added; the deployment's values win
    assert out["host"] == "10.0.0.1" and out["news"] == "http://10.0.0.1:11" and out["client"] == "http://10.0.0.1:1"
    assert out["control"] == "tok" and out["api"] == "1" and out["digest"] == "ab" and out["apps"] == ["news"]
    assert "not deployed: gitea" in out["missing"] and "start a new process" in out["late"]
    # every trial gets the session's screenshot rule, and a browser in a container unless one on the host is named
    assert out["environments"] == [
        ["ContainerWebEnvironment", "ContainerBrowser", "ContainerBrowserTools", "hash_only",
         {"runs": "container", "image": "sha256:1"}],
        ["WebEnvironment", "Browser", "BrowserTools", "hash_only", {"runs": "host", "executable": "/opt/chromium"}]]


def test_macos_status_reports_the_archive_and_the_seed(tmp_path, monkeypatch):
    from duplexcua.envs.macos import image

    info = E.status("macos", env_root=str(tmp_path))
    assert info["package"] is None and info["deployment"] is None
    text = E.format_status(info)
    assert "env pull macos" in text and "env up macos" in text

    folder = tmp_path / "macos"
    folder.mkdir()
    (folder / "package.json").write_text(json.dumps({"archive": "/x/seed.aar", "sha256": "ab" * 32}))
    (folder / "deployment.json").write_text(json.dumps({"seed": "duplexcua-seed-0123456789abcdef",
                                                        "service_digest": "cd" * 32, "origin": {"archive": "ab"}}))
    monkeypatch.setattr(image, "verified_deployment", lambda env_root=None: None)
    text = E.format_status(E.status("macos", env_root=str(tmp_path)))
    assert "duplexcua-seed-0123456789abcdef, ready" in text and "/x/seed.aar" in text

    def broken(env_root=None):
        raise ValueError("expected a cold stopped seed")
    monkeypatch.setattr(image, "verified_deployment", broken)
    assert "not usable: expected a cold stopped seed" in E.format_status(E.status("macos", env_root=str(tmp_path)))
