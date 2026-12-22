"""Open WebUI access (standard library only).

Application state is read straight from the SQLite database, opened read-only (`Db`): the API only shows a user's own
folders, chats and grants, and a read-only file handle cannot change anything.
"""
import json
import os
import sqlite3
import urllib.error
import urllib.parse
import urllib.request

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import data_dir, service_url

BASE_URL = service_url("openwebui")
DATA_DIR = data_dir("openwebui")
DB_PATH = os.path.join(DATA_DIR, "data", "webui.db")
__getattr__ = seed.manifest_path_attribute("openwebui")  # MANIFEST_PATH, resolved on access
# With the image that carries its data there is no database file on this host: Db reads a copy of webui.db from the
# control service of the image.
CONTROL_URL = os.environ.get("DUPLEXCUA_WEB_OPENWEBUI_CONTROL_URL") or None
CONTROL_TOKEN = os.environ.get("DUPLEXCUA_WEB_CONTROL_TOKEN") or None
USER_EMAIL = "jordan.lee@example.com"
USER_PASSWORD = "Cedar-Demo-2026"


class Db:
    """Read-only view of webui.db. Every call opens its own connection (the server keeps writing); with a control
    service, every call reads a consistent copy of the database as it is now."""

    def __init__(self, path=DB_PATH):
        self.uri = "file:" + urllib.parse.quote(path) + "?mode=ro"

    def connect(self):
        if not CONTROL_URL:
            return sqlite3.connect(self.uri, uri=True, timeout=10)
        req = urllib.request.Request(CONTROL_URL.rstrip("/") + "/webui-db",
                                     headers={image_names.SERVICE_TOKEN_HEADER: CONTROL_TOKEN} if CONTROL_TOKEN else {})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
        con = sqlite3.connect(":memory:")
        con.deserialize(data)
        return con

    def rows(self, sql, args=()):
        con = self.connect()
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()

    def one(self, sql, args=()):
        rows = self.rows(sql, args)
        return rows[0] if rows else None

    def user_id(self, email):
        row = self.one("select id from user where email = ?", (email,))
        return row and row["id"]

    def chats(self, user_id):
        out = self.rows("select * from chat where user_id = ? order by created_at, id", (user_id,))
        for c in out:
            c["chat"] = json.loads(c["chat"] or "{}")
            c["meta"] = json.loads(c["meta"] or "{}")
        return out

    def messages(self, chat_id):
        """chat_message rows of a chat, by id (content/files decoded)."""
        out = {}
        for m in self.rows("select * from chat_message where chat_id = ?", (chat_id,)):
            for k in ("content", "files", "meta", "error", "sources", "output"):
                if isinstance(m.get(k), str):
                    try:
                        m[k] = json.loads(m[k])
                    except ValueError:
                        pass
            out[m["id"]] = m
        return out

    def folders(self, user_id):
        out = self.rows("select * from folder where user_id = ? order by created_at, id", (user_id,))
        for f in out:
            f["data"] = json.loads(f["data"] or "{}") if isinstance(f["data"], str) else (f["data"] or {})
            f["meta"] = json.loads(f["meta"] or "{}") if isinstance(f["meta"], str) else (f["meta"] or {})
        return out

    def grants(self, resource_type, resource_id):
        return self.rows("select principal_type, principal_id, permission from access_grant "
                         "where resource_type = ? and resource_id = ?", (resource_type, resource_id))


def manifest():
    """The seed manifest in use for this deployment."""
    return seed.load_manifest("openwebui")
