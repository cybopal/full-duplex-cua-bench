"""Moodle web-service (REST) client (standard library only).

The checker token (fixed, created when the image is seeded) belongs to a service that exposes only read functions,
so anything holding it can read but not change the site.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import service_url

BASE_URL = service_url("moodle")
CHECKER_TOKEN = image_names.MOODLE_CHECKER_TOKEN
USER = "jordan-lee"
USER_PASSWORD = "Cedar-Demo-2026"
__getattr__ = seed.manifest_path_attribute("moodle")  # MANIFEST_PATH, resolved on access


class ApiError(Exception):
    def __init__(self, function, info):
        super().__init__(f"{function}: {info.get('errorcode')}: {info.get('message')}")
        self.errorcode = info.get("errorcode")
        self.info = info


def flatten(params, prefix=""):
    """{'a': [1, {'b': 2}]} -> [('a[0]', '1'), ('a[1][b]', '2')] (Moodle REST argument encoding)."""
    out = []
    items = params.items() if isinstance(params, dict) else enumerate(params)
    for key, value in items:
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, (dict, list, tuple)):
            out.extend(flatten(value, name))
        elif isinstance(value, bool):
            out.append((name, "1" if value else "0"))
        elif value is not None:
            out.append((name, str(value)))
    return out


class Client:
    def __init__(self, token=CHECKER_TOKEN, base_url=BASE_URL):
        self.token, self.base_url = token, base_url

    def call(self, function, **params):
        body = urllib.parse.urlencode([("wstoken", self.token), ("wsfunction", function),
                                       ("moodlewsrestformat", "json")] + flatten(params)).encode()
        req = urllib.request.Request(f"{self.base_url}/webservice/rest/server.php", data=body, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.loads(resp.read() or b"null")
        if isinstance(out, dict) and "exception" in out:
            raise ApiError(function, out)
        return out


def load_manifest(path=None):
    """The seed manifest: the file at `path`, or the one in use for this deployment."""
    if path is None:
        return seed.load_manifest("moodle")
    with open(path) as fh:
        return json.load(fh)
