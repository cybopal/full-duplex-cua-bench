"""PeerTube REST client (standard library only).

Tokens: PeerTube has no scoped or read-only tokens. State is read with two fixed access tokens that the image is
seeded with, and only GET requests are sent with them (ReadClient has no write methods):
- USER_READ_TOKEN belongs to jordan-lee: the watch history and private playlists are only visible to their owner;
- CHECKER_TOKEN belongs to a moderator: listing every comment of the instance needs that role.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import service_url

BASE_URL = service_url("peertube")
USER = "jordan-lee"
USER_PASSWORD = "Cedar-Demo-2026"
USER_READ_TOKEN = image_names.PEERTUBE_USER_READ_TOKEN
CHECKER_TOKEN = image_names.PEERTUBE_CHECKER_TOKEN
__getattr__ = seed.manifest_path_attribute("peertube")  # MANIFEST_PATH, resolved on access


class ApiError(Exception):
    def __init__(self, method, path, status, body):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class _Base:
    def __init__(self, base_url=BASE_URL):
        self.base_url = base_url

    def _token(self):
        raise NotImplementedError

    def request(self, method, path, body=None, query=None, missing=False, data=None, content_type=None):
        """JSON request against /api/v1. With missing=True a 404 returns None. `data` sends raw bytes."""
        url = f"{self.base_url}/api/v1{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        headers = {"Authorization": f"Bearer {self._token()}", "Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            content_type = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                out = resp.read()
        except urllib.error.HTTPError as e:
            if missing and e.code == 404:
                return None
            raise ApiError(method, path, e.code, e.read().decode(errors="replace")) from None
        return json.loads(out) if out.strip() else {}

    def get(self, path, query=None, missing=False):
        return self.request("GET", path, query=query, missing=missing)

    def get_all(self, path, query=None):
        """Every item of a paginated list endpoint ({"total", "data"})."""
        items, start = [], 0
        while True:
            page = self.get(path, query={**(query or {}), "start": start, "count": 100})
            items += page["data"]
            start += len(page["data"])
            if not page["data"] or start >= page["total"]:
                return items


class ReadClient(_Base):
    """GET-only client with one of the fixed read tokens."""

    def __init__(self, token, base_url=BASE_URL):
        super().__init__(base_url)
        self.token = token

    def _token(self):
        return self.token


def user_reader(base_url=BASE_URL):
    return ReadClient(USER_READ_TOKEN, base_url)


def checker_reader(base_url=BASE_URL):
    return ReadClient(CHECKER_TOKEN, base_url)


def load_manifest(path=None):
    """The seed manifest: the file at `path`, or the one in use for this deployment."""
    if path is None:
        return seed.load_manifest("peertube")
    with open(path) as fh:
        return json.load(fh)
