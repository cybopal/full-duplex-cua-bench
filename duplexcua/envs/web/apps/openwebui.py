"""Open WebUI: login, URL conditions, read-only state digest (SQLite database opened read-only) and changes."""
import hashlib
import json
from urllib.parse import urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.openwebui import USER_EMAIL, USER_PASSWORD, Db, manifest
from duplexcua.envs.web.trial_state import per_trial
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("openwebui")
DISPLAY_NAME = "Open WebUI"
ACCOUNT = USER_EMAIL
LOADING_MARKERS = ("Loading...", "Loading…")


def is_loading(snapshot: str) -> bool:
    """A page not rendered yet: only the skip link ('- link ...' + '- /url: "#main-content"'), or a small page
    showing a loading text. A rendered page can keep "Loading..." for good (the sidebar chat list's load-more row),
    so loading text on a full page does not count."""
    items = [ln for ln in snapshot.split("### Events", 1)[0].splitlines() if ln.strip().startswith("- ")]
    if len(items) <= 2 and "#main-content" in snapshot:
        return True
    return len(items) <= 20 and any(m in snapshot for m in LOADING_MARKERS)


def _path(url):
    return urlparse(url).path.rstrip("/")


def _with_chat_ids(text):
    """`text` with every {chat:<key>} replaced by the id of that seeded chat (ids differ between image builds)."""
    for key, cid in manifest()["chats"].items():
        text = text.replace("{chat:%s}" % key, cid)
    return text


# Open WebUI is a single-page app: opening a chat or a folder changes the URL; dialogs (Create/Edit Folder, Share,
# search, model picker, attach menu) do not.
PREDICATES = {
    # the prompt list or the prompt editor (creating a prompt may not change the URL)
    "openwebui.prompts_workspace": lambda url: _path(url).rstrip("/") == "/workspace/prompts" or _path(url).startswith("/workspace/prompts/"),
    # a chat, a folder (project) or the workspace; the home page included, where a folder is created in a dialog
    "openwebui.chat_workspace": lambda url: _path(url) == "" or _path(url) == "/" or _path(url).startswith(("/c/", "/folders/", "/workspace")),
    # a folder (project) page, where a new chat inside the folder starts
    "openwebui.folder_page": lambda url: _path(url).startswith("/folders/"),
    # any chat is open (found through search or the sidebar, or just created)
    "openwebui.chat_open": lambda url: _path(url).startswith("/c/"),
    # the prompt editor (Workspace -> Prompts -> new or existing prompt)
    "openwebui.prompt_editor": lambda url: _path(url).startswith("/workspace/prompts/"),
}

DOM_PREDICATES = PageRules("openwebui", PREDICATES, expand=_with_chat_ids)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/auth")
    await page.fill("input[type=email]", USER_EMAIL)
    await page.fill("input[type=password]", USER_PASSWORD)
    await page.press("input[type=password]", "Enter")
    await page.wait_for_url(lambda url: "/auth" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    """start_url may name a seeded chat as {chat:<key>}."""
    await page.goto(_with_chat_ids(task_url("openwebui", start_url)))


_database = per_trial("openwebui", Db)
_ids = per_trial("openwebui", dict)  # "jordan" -> the test user's id


def _h(value):
    return hashlib.sha1(json.dumps(value, sort_keys=True).encode()).hexdigest()[:10]


def _grants(resource_type):
    out = {}
    for g in _database().rows("select resource_id, principal_type, principal_id, permission from access_grant "
                      "where resource_type = ?", (resource_type,)):
        out.setdefault(g["resource_id"], []).append(f"{g['principal_type']}:{g['principal_id']}:{g['permission']}")
    return {k: sorted(v) for k, v in out.items()}


def state_digest() -> dict:
    """Flat dict: Jordan's folders (name, parent, system prompt hash, attached knowledge/files, access grants),
    chats (title, folder, archived, pinned, forked from, share id and snapshot time, share grants, and per message
    role / model / done / content hash), and his workspace objects: knowledge bases (name, description hash, file
    ids), uploaded files, notes (id -> name) and prompts (command, name, content hash)."""
    db, ids = _database(), _ids()
    if ids.get("jordan") is None:
        ids["jordan"] = db.user_id(USER_EMAIL)
    jordan = ids["jordan"]
    folder_grants, share_grants = _grants("folder"), _grants("shared_chat")
    shares = {r["id"]: r["updated_at"] for r in db.rows("select id, updated_at from shared_chat")}
    d = {}
    for f in db.folders(jordan):
        d[f"folder:{f['id']}"] = {
            "name": f["name"], "parent": f["parent_id"], "prompt": _h((f["data"] or {}).get("system_prompt") or ""),
            "files": sorted(x.get("id", "") for x in (f["data"] or {}).get("files") or []),
            "grants": folder_grants.get(f["id"], [])}
    for c in db.chats(jordan):
        msgs = ((c["chat"] or {}).get("history") or {}).get("messages") or {}
        d[f"chat:{c['id']}"] = {
            "title": c["title"], "folder": c["folder_id"], "archived": bool(c["archived"]), "pinned": bool(c["pinned"]),
            "forked": (c["meta"] or {}).get("forked_from") or (c["chat"] or {}).get("originalChatId"),
            "share": c["share_id"], "shared_at": shares.get(c["share_id"]), "share_grants": share_grants.get(c["id"], []),
            "msgs": {mid: [m.get("role"), m.get("model"), m.get("done"), _h(m.get("content"))]
                     for mid, m in msgs.items()}}
    d["knowledge"] = {k["id"]: [k["name"], _h(k["description"]),
                                sorted(r["file_id"] for r in db.rows("select file_id from knowledge_file "
                                                                      "where knowledge_id = ?", (k["id"],)))]
                      for k in db.rows("select id, name, description from knowledge where user_id = ?", (jordan,))}
    d["files"] = {f["id"]: f["filename"] for f in db.rows("select id, filename from file where user_id = ?",
                                                          (jordan,))}
    d["notes"] = {n["id"]: n["title"] for n in db.rows("select id, title from note where user_id = ?", (jordan,))}
    d["prompts"] = {x["id"]: [x["command"], x["name"], _h(x["content"])]
                    for x in db.rows("select id, command, name, content from prompt where user_id = ?", (jordan,))}
    return d


def _workspace_commits(prev, cur):
    out = []
    for key, created, changed, deleted in (
            ("knowledge", "openwebui.knowledge_created", "openwebui.knowledge_changed", "openwebui.knowledge_deleted"),
            ("files", "openwebui.file_uploaded", None, "openwebui.file_deleted"),
            ("notes", "openwebui.note_created", "openwebui.note_changed", "openwebui.note_deleted"),
            ("prompts", "openwebui.prompt_created", "openwebui.prompt_changed", "openwebui.prompt_deleted")):
        p, c = prev.get(key, {}), cur.get(key, {})
        for i in sorted(set(c) - set(p)):
            out.append({"kind": created, "object": c[i][0] if isinstance(c[i], list) else c[i]})
        for i in sorted(set(p) - set(c)):
            out.append({"kind": deleted, "object": p[i][0] if isinstance(p[i], list) else p[i]})
        if changed:
            for i in sorted(set(p) & set(c)):
                if p[i] != c[i]:
                    out.append({"kind": changed, "object": c[i][0] if isinstance(c[i], list) else c[i]})
    return out


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = _workspace_commits(prev, cur)
    folder_names = {k: v["name"] for d in (prev, cur) for k, v in d.items() if k.startswith("folder:")}
    seen_msgs = {mid for k, v in prev.items() if k.startswith("chat:") for mid in v["msgs"]}

    for key in sorted(k for k in set(prev) | set(cur) if k.startswith("folder:")):
        p, c = prev.get(key), cur.get(key)
        if c is None:
            out.append({"kind": "openwebui.folder_deleted", "object": p["name"]})
            continue
        if p is None:
            out.append({"kind": "openwebui.folder_created", "object": c["name"]})
            p = {**c, "grants": []}
        fields = [f for f in ("name", "parent", "prompt", "files") if p[f] != c[f]]
        if fields:
            out.append({"kind": "openwebui.folder_changed", "object": c["name"], "fields": fields})
        if p["grants"] != c["grants"]:
            out.append({"kind": "openwebui.folder_access_changed", "object": c["name"], "grants": c["grants"]})

    for key in sorted(k for k in set(prev) | set(cur) if k.startswith("chat:")):
        p, c = prev.get(key), cur.get(key)
        if c is None:
            out.append({"kind": "openwebui.chat_deleted", "object": p["title"]})
            continue
        if p is None:
            out.append({"kind": "openwebui.chat_forked" if c["forked"] else "openwebui.chat_created",
                        "object": c["title"]})
            p = {**c, "folder": c["folder"], "share": None, "shared_at": None, "share_grants": [], "msgs": {}}
        if p["folder"] != c["folder"]:
            out.append({"kind": "openwebui.chat_moved", "object": c["title"],
                        "folder": folder_names.get(f"folder:{c['folder']}", c["folder"])})
        if p["title"] != c["title"] and key in prev:
            out.append({"kind": "openwebui.chat_renamed", "object": c["title"]})
        if p["archived"] != c["archived"]:
            out.append({"kind": "openwebui.chat_archived", "object": c["title"], "archived": c["archived"]})
        if c["share"] and (p["share"] != c["share"] or p["shared_at"] != c["shared_at"]):
            out.append({"kind": "openwebui.chat_shared", "object": c["title"]})
        if p["share_grants"] != c["share_grants"]:
            out.append({"kind": "openwebui.share_access_changed", "object": c["title"], "grants": c["share_grants"]})
        for mid, m in c["msgs"].items():
            old = p["msgs"].get(mid)
            if old is None and mid in seen_msgs:  # copied into a fork / clone, not newly written
                continue
            if m[0] == "user" and old is None:
                out.append({"kind": "openwebui.message_sent", "object": f"{c['title']}/{mid}"})
            elif m[0] == "user" and old[3] != m[3]:
                out.append({"kind": "openwebui.message_edited", "object": f"{c['title']}/{mid}"})
            elif m[0] == "assistant" and m[2] is not False and (old is None or old[2] is False):
                out.append({"kind": "openwebui.reply_finished", "object": f"{c['title']}/{mid}", "model": m[1]})
    return out
