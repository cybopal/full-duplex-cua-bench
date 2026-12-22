"""Nextcloud client (standard library only).

WebDAV (files, trash bin, comments, CalDAV), OCS (sharing, notifications, ownership transfer) and the Deck REST API.
Reads are PROPFIND / REPORT / GET only.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.urls import service_url

BASE_URL = service_url("nextcloud")
ADMIN_USER = os.environ.get("DUPLEXCUA_WEB_NEXTCLOUD_ADMIN_USER", image_names.ADMIN_USER)
ADMIN_PASSWORD = os.environ.get("DUPLEXCUA_WEB_NEXTCLOUD_ADMIN_PASSWORD", image_names.ADMIN_PASSWORD)
USER = "jordan-lee"
USER_PASSWORD = "Cedar-Demo-2026"
__getattr__ = seed.manifest_path_attribute("nextcloud")  # MANIFEST_PATH, resolved on access

NS = {"d": "DAV:", "oc": "http://owncloud.org/ns", "nc": "http://nextcloud.org/ns",
      "cal": "urn:ietf:params:xml:ns:caldav", "cs": "http://calendarserver.org/ns/"}
for _p, _u in NS.items():
    ET.register_namespace(_p, _u)

# OCS share types / permission bits
SHARE_USER, SHARE_LINK = 0, 3
PERM_UPDATE, PERM_CREATE, PERM_DELETE = 2, 4, 8


class ApiError(Exception):
    def __init__(self, method, path, status, body):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


def app_passwords():
    """{login: app password}: the ones the last reset issued (``$DUPLEXCUA_WEB_WORK_DIR/scratch/nextcloud/``), else
    the seed manifest's. Read-only clients use these, not the login password: the server verifies a login password
    anew on every request, which makes a state reading several times slower."""
    if os.environ.get("DUPLEXCUA_WEB_WORK_DIR"):
        issued = os.path.join(os.environ["DUPLEXCUA_WEB_WORK_DIR"], "scratch", "nextcloud", "app_passwords.json")
        if os.path.isfile(issued):
            with open(issued) as fh:
                return json.load(fh)
    try:
        return seed.load_manifest("nextcloud").get("app_passwords", {})
    except FileNotFoundError:
        return {}


class Client:
    def __init__(self, user=USER, password=None, base_url=BASE_URL):
        self.user = user
        self.password = password or app_passwords().get(user) or (
            ADMIN_PASSWORD if user == ADMIN_USER else USER_PASSWORD)
        self.base_url = base_url
        token = base64.b64encode(f"{user}:{self.password}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}", "OCS-APIRequest": "true"}

    # ------------------------------------------------------------ transport
    def request(self, method, path, body=None, headers=None, query=None, missing=False):
        """Raw request; returns (status, headers, bytes). With missing=True a 404 returns None."""
        url = self.base_url + path
        if query:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
        hdrs = dict(self.headers)
        hdrs.update(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            body = body.encode()
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            if missing and e.code == 404:
                return None
            raise ApiError(method, path, e.code, e.read().decode(errors="replace")) from None

    def ocs(self, method, path, data=None, query=None):
        """OCS call (JSON); returns ocs.data."""
        q = {"format": "json", **(query or {})}
        _, _, out = self.request(method, path, body=data, query=q, headers={"Accept": "application/json"})
        return json.loads(out)["ocs"]["data"]

    def json(self, method, path, data=None, query=None):
        _, _, out = self.request(method, path, body=data, query=query, headers={"Accept": "application/json"})
        return json.loads(out) if out.strip() else None

    # ------------------------------------------------------------ files (WebDAV)
    def file_url(self, path, user=None):
        return f"/remote.php/dav/files/{user or self.user}/" + urllib.parse.quote(path.strip("/"))

    def propfind(self, dav_path, props, depth=1, missing=False):
        """[{"href", props...}] for a PROPFIND; props are 'prefix:name' strings."""
        body = ('<?xml version="1.0"?><d:propfind ' + " ".join(f'xmlns:{p}="{u}"' for p, u in NS.items())
                + "><d:prop>" + "".join(f"<{p}/>" for p in props) + "</d:prop></d:propfind>")
        res = self.request("PROPFIND", dav_path, body=body, headers={"Depth": str(depth),
                                                                      "Content-Type": "application/xml"},
                           missing=missing)
        if res is None:
            return None
        return parse_multistatus(res[2], props)

    def tree(self, root="/"):
        """{path: {"fileid", "type", "size", "etag", "comments"}} for every node under root (Depth: infinity)."""
        props = ["oc:fileid", "d:resourcetype", "oc:size", "d:getetag", "oc:comments-count", "d:getlastmodified",
                 "oc:owner-id"]
        base = f"/remote.php/dav/files/{self.user}"
        out = {}
        for item in self.propfind(self.file_url(root), props, depth="infinity"):
            path = "/" + urllib.parse.unquote(item["href"]).split(base, 1)[1].strip("/")
            if path == "/":
                continue
            out[path] = {"fileid": int(item["oc:fileid"]), "type": "dir" if item["d:resourcetype"] else "file",
                         "size": int(item["oc:size"] or 0), "etag": item["d:getetag"],
                         "comments": int(item["oc:comments-count"] or 0), "owner": item["oc:owner-id"]}
        return out

    def get_bytes(self, path, missing=False):
        res = self.request("GET", self.file_url(path), missing=missing)
        return None if res is None else res[2]

    # ------------------------------------------------------------ trash bin
    def trash(self):
        """[{"name", "original", "fileid", "deleted"}] of the trash bin."""
        base = f"/remote.php/dav/trashbin/{self.user}/trash"
        items = self.propfind(base, ["oc:fileid", "nc:trashbin-filename", "nc:trashbin-original-location",
                                     "nc:trashbin-deletion-time"], depth=1)
        return [{"name": i["nc:trashbin-filename"], "original": i["nc:trashbin-original-location"],
                 "fileid": int(i["oc:fileid"]), "deleted": int(i["nc:trashbin-deletion-time"] or 0),
                 "href": i["href"]}
                for i in items if not urllib.parse.unquote(i["href"]).rstrip("/").endswith("/trash")]

    def restore(self, item):
        dst = f"/remote.php/dav/trashbin/{self.user}/restore/" + item["href"].rstrip("/").rsplit("/", 1)[1]
        self.request("MOVE", item["href"], headers={"Destination": self.base_url + dst})

    # ------------------------------------------------------------ comments (files)
    def comments(self, fileid):
        """[{"id", "actor", "message", "mentions"}] on a file, oldest first."""
        body = ('<?xml version="1.0"?><oc:filter-comments xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                "<oc:limit>200</oc:limit><oc:offset>0</oc:offset></oc:filter-comments>")
        res = self.request("REPORT", f"/remote.php/dav/comments/files/{fileid}", body=body,
                           headers={"Content-Type": "application/xml"}, missing=True)
        if res is None:
            return []
        out = []
        for resp in ET.fromstring(res[2]).iter(f"{{{NS['d']}}}response"):
            prop = resp.find(".//d:prop", NS)
            if prop is None or prop.find("oc:id", NS) is None:
                continue
            mentions = [m.findtext("oc:mentionId", "", NS) for m in prop.iter(f"{{{NS['oc']}}}mention")]
            out.append({"id": int(prop.findtext("oc:id", "0", NS)), "actor": prop.findtext("oc:actorId", "", NS),
                        "message": prop.findtext("oc:message", "", NS), "mentions": mentions,
                        "verb": prop.findtext("oc:verb", "", NS)})
        return sorted(out, key=lambda c: c["id"])

    # ------------------------------------------------------------ sharing (OCS)
    def shares(self, path=None):
        """Outgoing shares of this user (optionally of one path)."""
        q = {"path": path} if path else {}
        return self.ocs("GET", "/ocs/v2.php/apps/files_sharing/api/v1/shares", query=q)

    def notifications(self):
        return self.ocs("GET", "/ocs/v2.php/apps/notifications/api/v2/notifications")

    # ------------------------------------------------------------ CalDAV
    def calendars(self):
        """{uri: {"name", "components", "invite": {login: "read"|"read-write"}, "href"}} of this user (oc:invite)."""
        base = f"/remote.php/dav/calendars/{self.user}/"
        props = ["d:displayname", "d:resourcetype", "cal:supported-calendar-component-set", "oc:invite"]
        body = ('<?xml version="1.0"?><d:propfind ' + " ".join(f'xmlns:{p}="{u}"' for p, u in NS.items())
                + "><d:prop>" + "".join(f"<{p}/>" for p in props) + "</d:prop></d:propfind>")
        _, _, raw = self.request("PROPFIND", base, body=body, headers={"Depth": "1",
                                                                      "Content-Type": "application/xml"})
        out = {}
        for resp in ET.fromstring(raw).iter(f"{{{NS['d']}}}response"):
            href = urllib.parse.unquote(resp.findtext("d:href", "", NS))
            ok = [ps.find("d:prop", NS) for ps in resp.findall("d:propstat", NS)
                  if "200" in (ps.findtext("d:status", "", NS) or "")]
            prop = ok[0] if ok else None
            if prop is None or prop.find("d:resourcetype/cal:calendar", NS) is None:
                continue
            uri = href.rstrip("/").rsplit("/", 1)[1]
            comps = sorted(c.get("name") for c in prop.iter(f"{{{NS['cal']}}}comp"))
            invite = {}
            for u in prop.iter(f"{{{NS['oc']}}}user"):
                who = urllib.parse.unquote(u.findtext("d:href", "", NS)).rstrip("/").rsplit("/", 1)[-1]
                access = u.find("oc:access", NS)
                invite[who] = "read-write" if access is not None and access.find("oc:read-write", NS) is not None \
                    else "read"
            out[uri] = {"name": prop.findtext("d:displayname", "", NS), "components": comps, "invite": invite,
                        "href": href}
        return out

    def calendar_objects(self, uri, user=None):
        """{object name: ics text} of one calendar (events and tasks)."""
        base = f"/remote.php/dav/calendars/{user or self.user}/{urllib.parse.quote(uri)}/"
        body = ('<?xml version="1.0"?><cal:calendar-query xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">'
                "<d:prop><d:getetag/><cal:calendar-data/></d:prop>"
                '<cal:filter><cal:comp-filter name="VCALENDAR"/></cal:filter></cal:calendar-query>')
        _, _, raw = self.request("REPORT", base, body=body, headers={"Depth": "1", "Content-Type": "application/xml"})
        out = {}
        for resp in ET.fromstring(raw).iter(f"{{{NS['d']}}}response"):
            data = resp.findtext(".//cal:calendar-data", None, NS)
            if data is not None:
                out[urllib.parse.unquote(resp.findtext("d:href", "", NS)).rsplit("/", 1)[1]] = data
        return out

    # ------------------------------------------------------------ Deck
    def deck(self, method, path, data=None):
        return self.json(method, "/index.php/apps/deck/api/v1.0" + path, data=data)

    def deck_ocs(self, method, path, data=None):
        return self.ocs(method, "/ocs/v2.php/apps/deck/api/v1.0" + path, data=data)


def parse_multistatus(raw, props):
    out = []
    for resp in ET.fromstring(raw).iter(f"{{{NS['d']}}}response"):
        item = {"href": resp.findtext("d:href", "", NS)}
        for p in props:
            prefix, name = p.split(":")
            el = resp.find(f".//d:propstat/d:prop/{prefix}:{name}", NS)
            if el is None:
                item[p] = None
            elif p == "d:resourcetype":
                item[p] = el.find("d:collection", NS) is not None
            else:
                item[p] = el.text
        out.append(item)
    return out


# ---------------------------------------------------------------- iCalendar helpers
def ical_components(text, kind):
    """Property dicts of every `kind` (VEVENT / VTODO) component; alarms under "VALARM".

    Each property maps to a list of (params dict, value) in file order; lines are unfolded.
    """
    lines = re.sub(r"\r?\n[ \t]", "", text).splitlines()
    out, stack = [], []
    for line in lines:
        if line.startswith("BEGIN:"):
            stack.append((line[6:].strip(), {}))
            continue
        if line.startswith("END:"):
            name, props = stack.pop()
            if name == "VALARM" and stack:
                stack[-1][1].setdefault("VALARM", []).append(props)
            elif name == kind:
                out.append(props)
            continue
        if not stack or ":" not in line:
            continue
        head, value = _split_prop(line)
        name, *params = head.split(";")
        pdict = {}
        for prm in params:
            k, _, v = prm.partition("=")
            pdict[k.upper()] = v.strip('"')
        stack[-1][1].setdefault(name.upper(), []).append((pdict, value))
    return out


def _split_prop(line):
    """Split 'NAME;PARAM="a:b":value' at the first colon outside quotes."""
    quoted = False
    for i, ch in enumerate(line):
        if ch == '"':
            quoted = not quoted
        elif ch == ":" and not quoted:
            return line[:i], line[i + 1:]
    return line, ""


def ical_text(value):
    return (value or "").replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";") \
        .replace("\\\\", "\\")
