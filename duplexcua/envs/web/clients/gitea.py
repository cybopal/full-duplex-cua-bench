"""Gitea REST client (standard library only)."""
import base64
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import service_url

BASE_URL = service_url("gitea")
ADMIN_USER = os.environ.get("DUPLEXCUA_WEB_GITEA_ADMIN_USER", image_names.ADMIN_USER)
ADMIN_PASSWORD = os.environ.get("DUPLEXCUA_WEB_GITEA_ADMIN_PASSWORD", image_names.ADMIN_PASSWORD)
USER_PASSWORD = "Cedar-Demo-2026"
__getattr__ = seed.manifest_path_attribute("gitea")  # MANIFEST_PATH, resolved on access


class ApiError(Exception):
    def __init__(self, method, path, status, body):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class Client:
    def __init__(self, user=ADMIN_USER, password=ADMIN_PASSWORD, sudo=None, base_url=BASE_URL):
        self.user = user
        self.password = password
        self.sudo = sudo
        self.base_url = base_url
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}", "Accept": "application/json"}
        if sudo:
            self.headers["Sudo"] = sudo

    def request(self, method, path, body=None, query=None, missing=False, raw=False):
        """JSON (or raw text) request against /api/v1. With missing=True a 404 returns None."""
        url = f"{self.base_url}/api/v1{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = None
        headers = dict(self.headers)
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data_out = resp.read()
        except urllib.error.HTTPError as e:
            if missing and e.code == 404:
                return None
            raise ApiError(method, path, e.code, e.read().decode(errors="replace")) from None
        if raw:
            return data_out.decode()
        return json.loads(data_out) if data_out.strip() else {}

    def get(self, path, query=None, missing=False):
        return self.request("GET", path, query=query, missing=missing)

    def text(self, path):
        return self.request("GET", path, raw=True)

    def exists(self, path):
        return self.get(path, missing=True) is not None

    def web_text(self, path, missing=False):
        """Text of a web (non-API) page, anonymous. With missing=True an HTTP error returns None."""
        try:
            with urllib.request.urlopen(f"{self.base_url}{path}", timeout=30) as resp:
                return resp.read().decode()
        except urllib.error.HTTPError as e:
            if missing:
                return None
            raise ApiError("GET", path, e.code, e.read().decode(errors="replace")) from None

    def wiki_pages(self, owner, repo):
        """{title: page path} of a public repo's wiki, read from the web page list. The wiki API of Gitea 1.22.6
        looks for refs/heads/master and fails for wikis on main, so the web pages are used instead."""
        page = self.web_text(f"/{owner}/{repo}/wiki/?action=_pages", missing=True) or ""
        found = re.findall(rf'<a href="/{re.escape(owner)}/{re.escape(repo)}/wiki/([^"]+)">([^<]*)</a>', page)
        return {html.unescape(title).strip(): html.unescape(sub) for sub, title in found}

    def wiki_raw(self, owner, repo, sub):
        return self.web_text(f"/{owner}/{repo}/wiki/raw/{sub}", missing=True)

    def file_text(self, owner, repo, path, ref):
        """Text of `path` at `ref`, or None if it does not exist there."""
        info = self.get(f"/repos/{owner}/{repo}/contents/{path}", query={"ref": ref}, missing=True)
        if info is None or info.get("type") != "file":
            return None
        return base64.b64decode(info["content"]).decode()
