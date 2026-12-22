"""Mattermost REST client (standard library only)."""
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import service_url

BASE_URL = service_url("mattermost")
ADMIN_USER = os.environ.get("DUPLEXCUA_WEB_MATTERMOST_ADMIN_USER", image_names.ADMIN_USER)
ADMIN_PASSWORD = os.environ.get("DUPLEXCUA_WEB_MATTERMOST_ADMIN_PASSWORD", image_names.ADMIN_PASSWORD)
USER_PASSWORD = "Cedar-Demo-2026"
USER = "jordan-lee"
__getattr__ = seed.manifest_path_attribute("mattermost")  # MANIFEST_PATH, resolved on access


class ApiError(Exception):
    def __init__(self, method, path, status, body):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class Client:
    """Logs in lazily as `login` (password auth) and keeps the session token, or uses a given access token."""

    def __init__(self, login=ADMIN_USER, password=ADMIN_PASSWORD, base_url=BASE_URL, token=None):
        self.login, self.password, self.base_url = login, password, base_url
        self.token = token
        self._lock = threading.Lock()

    def _auth(self):
        with self._lock:
            if self.token is None:
                req = urllib.request.Request(
                    f"{self.base_url}/api/v4/users/login", method="POST",
                    data=json.dumps({"login_id": self.login, "password": self.password}).encode(),
                    headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        self.token = resp.headers["Token"]
                except urllib.error.HTTPError as e:
                    raise ApiError("POST", "/users/login", e.code, e.read().decode(errors="replace")) from None
            return self.token

    def request(self, method, path, body=None, query=None, missing=False, data=None, content_type=None):
        """JSON request against /api/v4. With missing=True a 404 returns None. `data` sends raw bytes."""
        url = f"{self.base_url}/api/v4{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Authorization": f"Bearer {self._auth()}", "Accept": "application/json",
                   "X-Requested-With": "XMLHttpRequest"}
        if body is not None:
            data = json.dumps(body).encode()
            content_type = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                out = resp.read()
        except urllib.error.HTTPError as e:
            if missing and e.code == 404:
                return None
            raise ApiError(method, path, e.code, e.read().decode(errors="replace")) from None
        return json.loads(out) if out.strip() else {}

    def get(self, path, query=None, missing=False):
        return self.request("GET", path, query=query, missing=missing)

    def post(self, path, body=None, query=None):
        return self.request("POST", path, body=body if body is not None else {}, query=query)

    # ------------------------------------------------------------ lookups (by name, so task params stay stable)
    def user(self, username):
        return self.get(f"/users/username/{username}")

    def team(self, name):
        return self.get(f"/teams/name/{name}")

    def channel(self, team, name):
        """Channel `name` of team `team`, including archived ones; None if it does not exist."""
        t = self.team(team)
        return self.get(f"/teams/{t['id']}/channels/name/{name}", query={"include_deleted": "true"}, missing=True)

    def user_channels(self, username, include_deleted=False):
        """Every channel (all teams, DMs and group messages) `username` belongs to."""
        uid = self.user(username)["id"]
        return self.get(f"/users/{uid}/channels", query={"include_deleted": str(include_deleted).lower()})

    def direct_channel(self, user_a, user_b):
        """The DM channel between two usernames, read-only lookup; None if it does not exist."""
        a, b = self.user(user_a)["id"], self.user(user_b)["id"]
        name = "__".join(sorted([a, b]))
        return next((c for c in self.user_channels(user_a) if c["type"] == "D" and c["name"] == name), None)

    def posts(self, channel_id, include_deleted=False):
        """All posts of a channel, oldest first."""
        out, page = [], 0
        while True:
            q = {"page": page, "per_page": 200}
            if include_deleted:
                q["include_deleted"] = "true"
            res = self.get(f"/channels/{channel_id}/posts", query=q)
            batch = [res["posts"][pid] for pid in res["order"]]
            out.extend(batch)
            if len(batch) < 200:
                break
            page += 1
        return sorted(out, key=lambda p: (p["create_at"], p["id"]))

    def member_usernames(self, channel_id):
        ids = [m["user_id"] for m in self.get(f"/channels/{channel_id}/members", query={"per_page": 200})]
        return sorted(u["username"] for u in self.post("/users/ids", ids)) if ids else []


def jordan_reader(base_url=BASE_URL):
    """The test user's own session (drafts are only visible to their owner): the access token of the seed
    manifest, or a password login when there is no manifest."""
    try:
        token = seed.load_manifest("mattermost")["jordan_reader_token"]
    except FileNotFoundError:
        return Client(USER, USER_PASSWORD, base_url=base_url)
    return Client(USER, None, base_url=base_url, token=token)
