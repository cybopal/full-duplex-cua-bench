"""Apache Answer REST client (standard library only)."""
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import service_url

BASE_URL = service_url("answer")
ADMIN_EMAIL = image_names.ADMIN_EMAIL
ADMIN_PASSWORD = os.environ.get("DUPLEXCUA_WEB_ANSWER_ADMIN_PASSWORD", image_names.ADMIN_PASSWORD)
USER = "jordan-lee"
USER_EMAIL = "jordan.lee@example.com"
USER_PASSWORD = "Cedar-Demo-2026"
__getattr__ = seed.manifest_path_attribute("answer")  # MANIFEST_PATH, resolved on access


class ApiError(Exception):
    def __init__(self, method, path, status, body):
        super().__init__(f"{method} {path} -> {status}: {str(body)[:300]}")
        self.status = status
        self.body = body


class Client:
    """Logs in lazily by e-mail and password and keeps the access token. Paths are relative to /answer."""

    def __init__(self, email=ADMIN_EMAIL, password=ADMIN_PASSWORD, base_url=BASE_URL):
        self.email, self.password, self.base_url = email, password, base_url
        self.token = None
        self._lock = threading.Lock()

    def _call(self, method, path, body=None, query=None, token=None):
        url = f"{self.base_url}/answer{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = token
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                out = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try:
                out = json.loads(raw)
            except ValueError:
                raise ApiError(method, path, e.code, raw) from None
        if out.get("code") != 200:
            raise ApiError(method, path, out.get("code"), out.get("reason") or out)
        return out.get("data")

    def _auth(self):
        with self._lock:
            if self.token is None:
                data = self._call("POST", "/api/v1/user/login/email", {"e_mail": self.email, "pass": self.password})
                self.token = data["access_token"]
            return self.token

    def request(self, method, path, body=None, query=None):
        return self._call(method, path, body=body, query=query, token=self._auth())

    def get(self, path, query=None):
        return self.request("GET", path, query=query)

    def post(self, path, body=None):
        return self.request("POST", path, body=body if body is not None else {})

    def logout(self):
        """End this client's session (the server forgets the token)."""
        with self._lock:
            if self.token is not None:
                try:
                    self._call("GET", "/api/v1/user/logout", token=self.token)
                except (ApiError, urllib.error.URLError):
                    pass
                self.token = None

    def pages(self, path, query=None, page_size=100):
        """All items of a paginated list endpoint ({"count", "list"})."""
        out, page = [], 1
        while True:
            data = self.get(path, {**(query or {}), "page": page, "page_size": page_size})
            batch = data.get("list") or []
            out.extend(batch)
            if not batch or len(out) >= data.get("count", 0):
                return out
            page += 1

    # ------------------------------------------------------------ lookups (by title / author, stable across builds)
    def questions(self):
        """Every visible question (newest first); fields from /question/page incl. accepted_answer_id."""
        return self.pages("/api/v1/question/page", {"order": "newest"})

    def answers(self, question_id):
        return self.pages("/api/v1/answer/page", {"question_id": question_id, "order": "default"})

    def comments(self, object_id):
        """Comments on a question or answer, oldest first."""
        items = self.pages("/api/v1/comment/page", {"object_id": object_id, "query_cond": ""})
        return sorted(items, key=lambda c: (c["created_at"], c["comment_id"]))

    # ------------------------------------------------------------ the logged-in user's own lists
    def my_bookmarks(self):
        return self.pages("/api/v1/personal/collection/page")

    def my_votes(self):
        return self.pages("/api/v1/personal/vote/page")


def jordan_client(base_url=BASE_URL):
    """Jordan's own session: bookmarks and votes are only visible to their owner. Call logout() when done."""
    return Client(USER_EMAIL, USER_PASSWORD, base_url)
