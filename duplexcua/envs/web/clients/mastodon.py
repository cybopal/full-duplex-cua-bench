"""Mastodon REST client (standard library only).

Tokens: Mastodon has no password grant, so the image is seeded with fixed OAuth tokens:
- JORDAN_READ_TOKEN (jordan_lee, scope "read"): Jordan's own statuses including private mentions, filters,
  relationships, follows;
- ADMIN_READ_TOKEN (the administrator, Owner, scopes "read admin:read"): reports, which no user API lists.
State is read with ReadClient, which only sends GET requests.
"""
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import service_url

BASE_URL = service_url("mastodon")
USER = "jordan_lee"
USER_EMAIL = "jordan.lee@example.com"
USER_PASSWORD = "Cedar-Demo-2026"
JORDAN_READ_TOKEN = image_names.MASTODON_JORDAN_READ_TOKEN
ADMIN_READ_TOKEN = image_names.MASTODON_ADMIN_READ_TOKEN
__getattr__ = seed.manifest_path_attribute("mastodon")  # MANIFEST_PATH, resolved on access
# Every seeded object is dated before this; anything newer was made during a run.
SEED_END = "2026-10-24T00:00:00"

_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


class ApiError(Exception):
    def __init__(self, method, path, status, body):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class ReadClient:
    """GET-only client with a fixed token."""

    def __init__(self, token, base_url=BASE_URL):
        self.token, self.base_url = token, base_url

    def _call(self, method, url, data=None, content_type=None):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body, link = resp.read(), resp.headers.get("Link") or ""
        except urllib.error.HTTPError as e:
            raise ApiError(method, url[len(self.base_url):], e.code, e.read().decode(errors="replace")) from None
        return (json.loads(body) if body.strip() else {}), link

    def _url(self, path, query=None):
        url = f"{self.base_url}/api{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        return url

    def get(self, path, query=None, missing=False):
        """GET /api<path>; with missing=True a 404 returns None."""
        try:
            return self._call("GET", self._url(path, query))[0]
        except ApiError as e:
            if missing and e.status == 404:
                return None
            raise

    def get_all(self, path, query=None, limit=40):
        """Every item of a list endpoint, following the Link: rel="next" headers."""
        url, items = self._url(path, {**(query or {}), "limit": limit}), []
        while url:
            page, link = self._call("GET", url)
            items += page
            m = _NEXT.search(link)
            url = m.group(1) if m and page else None
        return items


def jordan_reader(base_url=BASE_URL):
    return ReadClient(JORDAN_READ_TOKEN, base_url)


def admin_reader(base_url=BASE_URL):
    return ReadClient(ADMIN_READ_TOKEN, base_url)


def load_manifest(path=None):
    """The seed manifest: the file at `path`, or the one in use for this deployment."""
    if path is None:
        return seed.load_manifest("mastodon")
    with open(path) as fh:
        return json.load(fh)


def plain_text(content):
    """Status HTML -> text: paragraphs and <br> become newlines, tags dropped, entities unescaped."""
    text = re.sub(r"<br\s*/?>", "\n", content or "")
    text = re.sub(r"</p>\s*<p>", "\n\n", text)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def without_leading_mentions(text):
    """'@morgan_hale @x Hello' -> 'Hello' (the web composer puts the recipients' handles first)."""
    return re.sub(r"^(?:@[\w.@-]+\s+)+", "", text).strip()
