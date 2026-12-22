"""Navidrome client (standard library only): the Subsonic / OpenSubsonic API under /rest (password auth, JSON).

State is read only with read methods and Jordan's account (getPlaylists, getPlaylist, search3, getNowPlaying):
Jordan's private playlists are only visible to their owner. Note that Navidrome records the calling client in its
player list (last seen), which is not part of any checked state.
"""
import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request


from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import service_url

BASE_URL = service_url("navidrome")
USER = "jordan-lee"
USER_PASSWORD = "Cedar-Demo-2026"
__getattr__ = seed.manifest_path_attribute("navidrome")  # MANIFEST_PATH, resolved on access
API_VERSION = "1.16.1"
CLIENT_NAME = image_names.NAVIDROME_CLIENT


class ApiError(Exception):
    pass


class Subsonic:
    def __init__(self, user=USER, password=USER_PASSWORD, base_url=BASE_URL):
        self.user, self.password, self.base_url = user, password, base_url.rstrip("/")

    def call(self, method, **params):
        """GET /rest/<method>; list values repeat the parameter. Returns the subsonic-response object."""
        salt = hashlib.md5(f"{self.user}:{method}".encode()).hexdigest()[:8]
        query = {"u": self.user, "t": hashlib.md5((self.password + salt).encode()).hexdigest(), "s": salt,
                 "v": API_VERSION, "c": CLIENT_NAME, "f": "json"}
        query.update({k: v for k, v in params.items() if v is not None})
        url = f"{self.base_url}/rest/{method}?" + urllib.parse.urlencode(query, doseq=True)
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                body = json.loads(resp.read())["subsonic-response"]
        except urllib.error.HTTPError as e:
            raise ApiError(f"{method} -> HTTP {e.code}: {e.read()[:300]!r}") from None
        if body.get("status") != "ok":
            raise ApiError(f"{method} -> {body.get('error')}")
        return body
