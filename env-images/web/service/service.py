#!/usr/bin/env python3
"""Environment service of the Web application images: env-api v1 (see ENV_API.md). Standard library only.

The service is the entrypoint of an application image. It restores the data directories from the seed kept
in the image, starts the application (the image's own entrypoint and command, given after "--"), and serves

    GET  /status     interface version, service digest, readiness, seed identifier
    POST /reset      stop the application, restore the data directories, start it, run the image's hook
    POST /stop       stop the application (data untouched)
    POST /restore    restore the data directories (refused while the application runs)
    POST /start      start the application
    GET  <route>     consistent copies of SQLite databases (DUPLEXCUA_SERVICE_SQLITE), hook routes

An application whose state spans several containers is reset by one call to its main container's service,
which resets the others first (peers) and can call further ones once it runs again (followers).

Settings (environment variables, all optional):

    DUPLEXCUA_SERVICE_SEED_ROOT      directory that holds the seed: <root>/<name> per data directory, <root>/ID
    DUPLEXCUA_SERVICE_SEED_DIRS      "name=/path,name=/path": <root>/<name> is the seed of /path
    DUPLEXCUA_SERVICE_SEED_MTIME     modification time (epoch seconds) for restored files whose own is 0; an
                                     image export writes 0, which some applications take for "no such file"
    DUPLEXCUA_SERVICE_PEERS          "http://db:8877,...": services reset, and waited for, before this one restarts
    DUPLEXCUA_SERVICE_FOLLOWERS      "http://web:8877,...": services reset after this one is ready again
    DUPLEXCUA_SERVICE_RUN_AS         "uid:gid" the application runs as (default: as this service)
    DUPLEXCUA_SERVICE_READY_PORT     TCP port that listens once the application is up
    DUPLEXCUA_SERVICE_READY_COMMAND  shell command that exits with status 0 once the application is usable
    DUPLEXCUA_SERVICE_READY_TIMEOUT  seconds a reset waits for readiness before it runs the hook (default 120)
    DUPLEXCUA_SERVICE_STOP_SIGNAL    signal that stops the application (default TERM)
    DUPLEXCUA_SERVICE_STOP_TIMEOUT   seconds until KILL (default 20)
    DUPLEXCUA_SERVICE_SQLITE         "/route=/path/to.db,...": GET <route> returns a copy of the database
    DUPLEXCUA_SERVICE_HOOK           name of a module in hooks/ with the image's own steps
    DUPLEXCUA_SERVICE_PORT           port to listen on (default 8877)
    DUPLEXCUA_SERVICE_TOKEN          when set, every request must carry it in the X-FDCUA-Token header

A hook module may define ``ready(service) -> bool`` (a further readiness condition), ``after_restore(service)``
(runs whenever the data directories were restored, before the application starts), ``after_start(service,
params) -> dict | None`` (runs at the end of a reset, once the application is ready; the result is added to
the reset's outputs), ``reset(service, params) -> dict | None`` (replaces the stop / restore / start sequence),
``seed(service) -> str | None`` and ``ROUTES`` (``{"/path": function(service) -> (bytes, content type)}``).
"""
import importlib
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENV_API = "1"
TOKEN_HEADER = "X-FDCUA-Token"
HERE = os.path.dirname(os.path.abspath(__file__))
PREFIX = "DUPLEXCUA_SERVICE_"
MAX_BODY = 1 << 20
PEER_TIMEOUT = 600  # one request to another service; a reset there may import a database
SQLITE_TYPE = "application/vnd.sqlite3"


def setting(name, default=""):
    return os.environ.get(PREFIX + name, default)


def pairs(value):
    return dict(item.split("=", 1) for item in value.split(",") if item)


def digest():
    """The content hash of the service source this image was built from (written by the image build)."""
    try:
        with open(os.path.join(HERE, "DIGEST")) as fh:
            return fh.read().strip() or None
    except OSError:
        return None


def sqlite_copy(path, lock=None):
    """Bytes of a transactionally consistent copy of a SQLite database, in rollback-journal mode (a copy in
    write-ahead-log mode cannot be opened from memory)."""
    with (lock or threading.Lock()), tempfile.TemporaryDirectory() as tmp:
        target = os.path.join(tmp, "copy.db")
        source = sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=10)
        try:
            out = sqlite3.connect(target)
            try:
                source.backup(out)
                out.execute("PRAGMA journal_mode=DELETE")
            finally:
                out.close()
        finally:
            source.close()
        with open(target, "rb") as fh:
            return fh.read()


def listening(port, host="127.0.0.1", timeout=2):
    with socket.socket() as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


class Service:
    """The application process of this container and its seed."""

    def __init__(self, command, environ=None):
        get = (lambda name, default="": (environ or os.environ).get(PREFIX + name, default))
        self.command = list(command)
        self.seed_root = get("SEED_ROOT", "/opt/duplexcua/seed")
        self.dirs = pairs(get("SEED_DIRS"))
        self.seed_mtime = int(get("SEED_MTIME", "0"))
        self.peers = [u for u in get("PEERS").split(",") if u]
        self.followers = [u for u in get("FOLLOWERS").split(",") if u]
        self.run_as = [int(x) for x in get("RUN_AS").split(":") if x]
        self.ready_port = int(get("READY_PORT", "0"))
        self.ready_command = get("READY_COMMAND")
        self.ready_timeout = float(get("READY_TIMEOUT", "120"))
        self.stop_signal = getattr(signal, "SIG" + get("STOP_SIGNAL", "TERM"))
        self.stop_timeout = float(get("STOP_TIMEOUT", "20"))
        self.sqlite = pairs(get("SQLITE"))
        self.token = get("TOKEN") or None
        self.hook_name = get("HOOK") or None
        self.hook = importlib.import_module("hooks." + self.hook_name) if self.hook_name else None
        self.digest = digest()
        self.lock = threading.RLock()
        self.child = None

    # ---------------------------------------------------------------- state
    def seed(self):
        custom = getattr(self.hook, "seed", None)
        if custom:
            return custom(self)
        try:
            with open(os.path.join(self.seed_root, "ID")) as fh:
                return fh.read().strip()
        except OSError:
            return None

    def running(self):
        if not self.command:  # the application is supervised by something else in this container
            return True
        return self.child is not None and self.child.poll() is None

    def ready(self):
        if not self.running():
            return False
        if self.ready_port and not listening(self.ready_port):
            return False
        if self.ready_command and subprocess.run(["sh", "-c", self.ready_command], stdin=subprocess.DEVNULL,
                                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            return False
        extra = getattr(self.hook, "ready", None)
        return bool(extra(self)) if extra else True

    def status(self):
        routes = sorted(set(self.sqlite) | set(getattr(self.hook, "ROUTES", {})))
        return {"env_api": ENV_API, "service_digest": self.digest, "ready": self.ready(),
                "running": self.running(), "seed": self.seed(), "hook": self.hook_name, "routes": routes}

    # ---------------------------------------------------------------- the application process
    def start(self):
        with self.lock:
            if self.command and not self.running():
                who = {"user": self.run_as[0], "group": self.run_as[1], "extra_groups": []} if self.run_as else {}
                self.child = subprocess.Popen(self.command, start_new_session=True, **who)

    def stop(self):
        """Stop the application and everything it started (its process group)."""
        with self.lock:
            if self.child is None:
                return
            for sig, wait in ((self.stop_signal, self.stop_timeout), (signal.SIGKILL, 10)):
                try:
                    os.killpg(self.child.pid, sig)
                except ProcessLookupError:
                    break
                deadline = time.monotonic() + wait
                while time.monotonic() < deadline:
                    self.child.poll()
                    try:
                        os.killpg(self.child.pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.05)
                else:
                    continue
                break
            self.child.wait()
            self.child = None

    def restore(self):
        """Replace the contents of every data directory by its seed (the directories may be mount points)."""
        with self.lock:
            if self.command and self.running():
                raise RuntimeError("the application is running: stop it before restore")
            for name, path in self.dirs.items():
                os.makedirs(path, exist_ok=True)
                for entry in os.listdir(path):
                    full = os.path.join(path, entry)
                    shutil.rmtree(full) if os.path.isdir(full) and not os.path.islink(full) else os.unlink(full)
                subprocess.run(["cp", "-a", os.path.join(self.seed_root, name) + "/.", path + "/"], check=True)
                if self.seed_mtime:
                    self.date_files(path)
            after = getattr(self.hook, "after_restore", None)
            if after:
                after(self)

    def date_files(self, root):
        """Give every file below ``root`` with modification time 0 the one of the settings."""
        for directory, _, names in os.walk(root):
            for name in names:
                path = os.path.join(directory, name)
                if not os.path.islink(path) and os.stat(path).st_mtime == 0:
                    os.utime(path, (self.seed_mtime, self.seed_mtime))

    def wait_ready(self, timeout=None, poll=0.1):
        timeout = self.ready_timeout if timeout is None else timeout
        deadline = time.monotonic() + timeout
        while not self.ready():
            if time.monotonic() > deadline:
                raise TimeoutError("the application is not ready after %g s" % timeout)
            time.sleep(poll)

    # ---------------------------------------------------------------- other services of the application
    def call(self, url, path, method="POST", body=None, timeout=PEER_TIMEOUT):
        headers = {TOKEN_HEADER: self.token} if self.token else {}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        request = urllib.request.Request(url + path, data=data, method=method, headers=headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=timeout) as response:
                answer = json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError("%s %s%s -> HTTP %d: %s" % (method, url, path, exc.code,
                                                           exc.read(2000).decode(errors="replace")))
        if answer.get("env_api") != ENV_API:
            raise RuntimeError("%s%s answers with interface version %r, expected %r"
                               % (url, path, answer.get("env_api"), ENV_API))
        return answer

    def reset_others(self, urls, params, timeout=120):
        """Reset the services at ``urls``, wait until each is ready, and return their outputs."""
        outputs = {}
        for url in urls:
            outputs.update(self.call(url, "/reset", body={"params": params}).get("outputs") or {})
        deadline = time.monotonic() + timeout
        for url in urls:
            while not self.call(url, "/status", "GET", timeout=10)["ready"]:
                if time.monotonic() > deadline:
                    raise TimeoutError("%s not ready after %g s" % (url, timeout))
                time.sleep(0.1)
        return outputs

    def reset(self, params=None):
        """The whole reset; returns ``{"reset_s": seconds, "outputs": {...}}``."""
        params = dict(params or {})
        began = time.monotonic()
        outputs = {}
        with self.lock:
            custom = getattr(self.hook, "reset", None)
            if custom:
                outputs.update(custom(self, params) or {})
            else:
                self.stop()
                outputs.update(self.reset_others(self.peers, params))
                self.restore()
                self.start()
            after = getattr(self.hook, "after_start", None)
            if after or self.followers:
                self.wait_ready()
            if after:
                outputs.update(after(self, params) or {})
            outputs.update(self.reset_others(self.followers, params))
        return {"reset_s": round(time.monotonic() - began, 2), "outputs": outputs}


class Handler(BaseHTTPRequestHandler):
    service = None  # set by serve()

    def _send(self, code, body, content_type="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(dict(body, env_api=ENV_API)).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _params(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        if length > MAX_BODY:
            raise ValueError("request body too large")
        body = json.loads(self.rfile.read(length))
        params = body.get("params", {}) if isinstance(body, dict) else None
        if not isinstance(params, dict) or not all(isinstance(v, str) for v in params.values()):
            raise ValueError('the request body must be {"params": {"<name>": "<text>", ...}}')
        return params

    def _handle(self, routes):
        service = self.service
        if service.token and self.headers.get(TOKEN_HEADER) != service.token:
            return self._send(403, {"error": "bad token"})
        route = routes.get(self.path)
        if route is None:
            return self._send(404, {"error": "not found"})
        try:
            params = self._params() if self.command == "POST" else {}
        except (ValueError, TypeError) as exc:
            return self._send(400, {"error": "%s: %s" % (type(exc).__name__, exc)})
        try:
            answer = route(params)
        except Exception as exc:  # reported to the caller: a failed reset must not look like a reset
            return self._send(500, {"error": "%s: %s" % (type(exc).__name__, exc)})
        if isinstance(answer, tuple):
            return self._send(200, *answer)
        self._send(200, answer)

    def do_GET(self):
        service = self.service
        routes = {"/status": lambda params: service.status()}
        for path, database in service.sqlite.items():
            routes[path] = lambda params, database=database: (sqlite_copy(database, service.lock), SQLITE_TYPE)
        for path, function in getattr(service.hook, "ROUTES", {}).items():
            routes[path] = lambda params, function=function: function(service)
        self._handle(routes)

    def do_POST(self):
        service = self.service
        self._handle({"/reset": service.reset,
                      "/stop": lambda params: service.stop() or {"running": service.running()},
                      "/restore": lambda params: service.restore() or {"restored": sorted(service.dirs)},
                      "/start": lambda params: service.start() or {"running": service.running()}})

    def log_message(self, format, *args):
        pass


def serve(service, port):
    handler = type("Handler", (Handler,), {"service": service})
    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv):
    command = argv[argv.index("--") + 1:] if "--" in argv else []
    sys.path.insert(0, HERE)
    service = Service(command)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    boot = getattr(service.hook, "boot", None)
    if boot:
        boot(service)
    elif command:
        service.restore()  # every container starts from the seed
    serve(service, int(setting("PORT", "8877")))
    service.start()
    while not stopping.is_set():
        time.sleep(0.2)
    service.stop()


if __name__ == "__main__":
    main(sys.argv)
