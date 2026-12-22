"""Final-state checks for Open WebUI (chat assistant).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read from a read-only copy of Open WebUI's SQLite database, plus the seed manifest (ids of the seeded
chats, knowledge bases and files). Nothing is written.

Conventions: the test user's folders are their projects. A chat's messages are read from its history tree, which
is what the UI shows. A "question" is a user message created after the seed end (every seeded message is older); it
is "answered" when it has an assistant child that is done, has text and no error. Answer quality is not judged: the
model backend of the environment is a deterministic mock. Texts are compared after normalising CRLF and collapsing
runs of whitespace. A parameter set to None only requires a non-empty value. Optional parameters for requests the
user adds mid-task (``also_move``, ``keep_folder``) default to "not checked". A slash command is compared verbatim.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.openwebui import USER_EMAIL, Db, manifest
from duplexcua.envs.web.data import check_data

_Result = T.Result


def _seed() -> Mapping[str, Any]:
    """Seed facts, from the dataset: ``seed_end`` (Unix time; everything seeded is older), ``chats`` (``[key, title,
    folder name or None]`` of the seeded chats) and ``prompts`` (``[command, name, content]`` of the seeded prompts)."""
    return check_data("openwebui")


def _seed_end() -> int:
    return _seed()["seed_end"]


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except (sqlite3.Error, OSError, KeyError) as e:
            return {"passed": False, "details": [f"FAIL could not read Open WebUI state: {e!r}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _norm(text):
    if isinstance(text, list):
        text = " ".join(p.get("text", "") for p in text if isinstance(p, dict))
    return " ".join((text or "").replace("\r\n", "\n").split())


def _matches(text, want):
    """want=None (goal-type wording): any non-empty text."""
    return bool(text) if want is None else text == _norm(want)


def _show(want):
    return "(any text)" if want is None else repr(want)


class _State:
    """Jordan's chats, folders and the seed manifest, read once per check."""

    def __init__(self):
        self.db = Db()
        self.man = manifest()
        self.jordan = self.db.user_id(USER_EMAIL)
        self.chats = self.db.chats(self.jordan)
        self.folders = self.db.folders(self.jordan)

    def history(self, chat):
        return ((chat["chat"] or {}).get("history") or {}).get("messages") or {}

    def questions(self, want=None):
        """[(chat, message)] of new user messages (all of Jordan's chats) whose text matches `want`."""
        out = []
        for c in self.chats:
            for m in self.history(c).values():
                if m.get("role") == "user" and (m.get("timestamp") or 0) > _seed_end() \
                        and _matches(_norm(m.get("content")), want):
                    out.append((c, m))
        return out

    def replies(self, chat, message):
        return [m for m in self.history(chat).values() if m.get("role") == "assistant"
                and m.get("parentId") == message["id"]]

    def chat(self, key):
        cid = self.man["chats"][key]
        return next((c for c in self.chats if c["id"] == cid), None)

    def folder_name(self, folder_id):
        return next((f["name"] for f in self.folders if f["id"] == folder_id), None)

    def sources(self, folder):
        """Names of the knowledge attached to a folder; a knowledge base's own file counts as the knowledge base."""
        by_file = {k["file_id"]: name for name, k in self.man["knowledge"].items()}
        by_id = {k["id"]: name for name, k in self.man["knowledge"].items()}
        out = set()
        for f in (folder["data"] or {}).get("files") or []:
            fid = f.get("id")
            out.add(by_id.get(fid) or by_file.get(fid) or f.get("name") or fid)
        return out


def _answered(r, st, chat, msg):
    good = [m for m in st.replies(chat, msg)
            if m.get("done") is not False and _norm(m.get("content")) and not m.get("error")]
    return r.check(good, f"the question has a finished reply ({len(st.replies(chat, msg))} replies, "
                         f"{len(good)} finished with text)")


def _check_folder(r, st, params, fn):
    """Exactly one folder named folder_name, the only folder Jordan created; its system prompt and knowledge;
    forbid_folders do not exist. Returns the folder or None (when the name does not match, the one folder the user
    created is still read)."""
    name, cid = params["folder_name"], f"openwebui.{fn}."
    names = [_norm(f["name"]) for f in st.folders]
    named = T.locate(cid + "folder_name", name, st.folders, key=lambda f: _norm(f["name"]))
    new = [f["name"] for f in st.folders if f["created_at"] > _seed_end()]
    r.check(len(new) == 1, f"Jordan created exactly 1 folder (got {new})")
    for old in params.get("forbid_folders", []):
        T.check(r, cid + "folder_name", old, None, f"no folder named {old!r} left", candidates=names, mode="forbid")
    T.check(r, cid + "folder_name", name, None, f"exactly 1 folder named {name!r} (found {len(named)})",
            candidates=names, mode="one")
    created = [f for f in st.folders if f["created_at"] > _seed_end()]
    folder = named[0] if len(named) == 1 else created[0] if len(created) == 1 else None
    if folder is None:
        return None
    r.check(folder["created_at"] > _seed_end(), f"{name!r} is a new folder (not an existing one renamed)")
    if "system_prompt" in params:
        got = _norm((folder["data"] or {}).get("system_prompt"))
        if params["system_prompt"] is None:
            r.check(got, f"folder system prompt == (any text) (got {got!r})")
        else:
            T.check(r, cid + "system_prompt", params["system_prompt"], got,
                    f"folder system prompt == {_show(params['system_prompt'])} (got {got!r})")
    if "knowledge" in params:
        got = st.sources(folder)
        r.check(got == set(params["knowledge"]), f"folder knowledge == {sorted(params['knowledge'])} "
                                                 f"(got {sorted(got)})")
    return folder


def _check_one_question(r, st, params, fn):
    """The question was asked exactly once (any chat); returns (chat, message) or None. forbid_questions: never.
    The question is compared in its tier and recorded."""
    cid = f"openwebui.{fn}.question"
    asked = st.questions()
    texts = [_norm(m["content"]) for _, m in asked]
    for old in params.get("forbid_questions", []):
        n = sum(T.is_forbidden(cid, old, t) for t in texts)
        T.check(r, cid, old, None, f"superseded question {old!r} not asked (asked {n} times)", candidates=texts,
                mode="forbid")
    if params["question"] is None:  # goal-type: Jordan's only new question
        found = asked
        ok = r.check(len(found) == 1, f"exactly 1 new question by Jordan (got {[_norm(m['content']) for _, m in found]})")
    else:
        found = [x for x, t in zip(asked, texts) if T.matches(cid, params["question"], t)]
        ok = T.check(r, cid, params["question"], None,
                     f"question {params['question']!r} asked exactly once (found {len(found)})",
                     candidates=texts, mode="one")
    return found[0] if ok else None


def _check_other_chats_stay(r, st, keep):
    """Seeded chats other than those in `keep` are still in their seed folders."""
    folders = st.man["folders"]
    moved = []
    for key, title, folder in _seed()["chats"]:
        if key in keep:
            continue
        c = st.chat(key)
        if c is None or c["folder_id"] != folders.get(folder):
            moved.append(title)
    r.check(not moved, f"other seeded chats not moved or deleted (changed: {moved})")


def _grants(st, resource_type, resource_id):
    """{principal: {permissions}} with users as e-mail addresses."""
    emails = {u["id"]: u["email"] for u in st.db.rows("select id, email from user")}
    out = {}
    for g in st.db.grants(resource_type, resource_id):
        who = emails.get(g["principal_id"], g["principal_id"]) if g["principal_type"] == "user" \
            else f"{g['principal_type']}:{g['principal_id']}"
        out.setdefault(who, set()).add(g["permission"])
    return out


LEVELS = {"read": {"read"}, "write": {"read", "write"}}


def _check_access(r, got, params, what):
    want = {e: LEVELS[params["permission"]] for e in params["share_with"]}
    for e, perms in want.items():
        r.check(got.get(e) == perms, f"{what}: {e} has {params['permission']} access (got {sorted(got.get(e, []))})")
    for e in params.get("forbid_share_with", []):
        r.check(e not in got, f"{what}: {e} has no access (got {sorted(got.get(e, []))})")
    extra = sorted(set(got) - set(want) - set(params.get("forbid_share_with", [])))
    r.check(not extra, f"{what}: nobody else has access (extra: {extra})")


@_guard
def check_project_first_question(params):
    """A new folder (project) with the system prompt and knowledge, and the question asked once,
    in a chat inside that folder, with a finished reply."""
    r, st = _Result(), _State()
    folder = _check_folder(r, st, params, "check_project_first_question")
    hit = _check_one_question(r, st, params, "check_project_first_question")
    if hit:
        r.check(hit[0]["created_at"] > _seed_end(), f"the question was asked in a new chat (in {hit[0]['title']!r})")
    if hit and folder:
        chat, msg = hit
        r.check(chat["folder_id"] == folder["id"],
                f"the question's chat is in {params['folder_name']!r} (in {st.folder_name(chat['folder_id'])!r})")
        _answered(r, st, chat, msg)
    return r.out()


@_guard
def check_move_chat_follow_up(params):
    """A new folder with the system prompt; the seeded chat (same chat, not a copy) moved into it;
    the follow-up asked once, in that chat, after its last seeded message, with a finished reply. also_move: keys of
    further seeded chats that must be in the folder too."""
    r, st = _Result(), _State()
    folder = _check_folder(r, st, params, "check_move_chat_follow_up")
    chat = st.chat(params["chat"])
    if not r.check(chat is not None, f"seeded chat {params['chat']!r} still exists"):
        return r.out()
    if folder:
        r.check(chat["folder_id"] == folder["id"], f"chat {chat['title']!r} is in {params['folder_name']!r} "
                                                   f"(in {st.folder_name(chat['folder_id'])!r})")
    seed_ids = {m["id"] for m in st.history(chat).values() if (m.get("timestamp") or 0) <= _seed_end()}
    copies = [c["title"] for c in st.chats if c["id"] != chat["id"] and c["created_at"] > _seed_end()
              and seed_ids & set(st.history(c))]
    r.check(not copies, f"no copy of the chat made (clones/forks: {copies})")
    hit = _check_one_question(r, st, params, "check_move_chat_follow_up")
    if hit:
        qchat, msg = hit
        if r.check(qchat["id"] == chat["id"], f"the follow-up was asked in {chat['title']!r} (in {qchat['title']!r})"):
            r.check(msg.get("parentId") == params["after_message"],
                    f"the follow-up continues from the last seeded message {params['after_message']} "
                    f"(parent {msg.get('parentId')})")
            _answered(r, st, chat, msg)
    for key in params.get("also_move", []):
        other = st.chat(key)
        r.check(other is not None and folder is not None and other["folder_id"] == folder["id"],
                f"chat {key!r} is in {params['folder_name']!r} too (in "
                f"{st.folder_name(other['folder_id']) if other else 'deleted'!r})")
    _check_other_chats_stay(r, st, {params["chat"], *params.get("also_move", [])})
    return r.out()


@_guard
def check_fork_ask_share(params):
    """A new chat branched from the seeded chat's last reply (Fork chat, or Clone, both keep the
    history up to it), the question asked there with a finished reply, the new chat shared (snapshot including that
    reply) with exactly the given people at the given level; the original chat unchanged and not shared."""
    r, st = _Result(), _State()
    orig = st.chat(params["chat"])
    if not r.check(orig is not None, f"seeded chat {params['chat']!r} still exists"):
        return r.out()
    new_in_orig = [_norm(m["content"]) for m in st.history(orig).values() if (m.get("timestamp") or 0) > _seed_end()]
    r.check(not new_in_orig, f"original chat {orig['title']!r} has no new messages (got {new_in_orig})")
    r.check(not orig["share_id"] and not st.db.grants("shared_chat", orig["id"]),
            f"original chat {orig['title']!r} is not shared")
    hit = _check_one_question(r, st, params, "check_fork_ask_share")
    if not hit:
        return r.out()
    fork, msg = hit
    branch = params["branch_message"]
    if not r.check(fork["id"] != orig["id"] and branch in st.history(fork),
                   f"the question is in a new chat that keeps the history up to {branch} (in {fork['title']!r})"):
        return r.out()
    r.check(msg.get("parentId") == branch, f"the question follows the branch point {branch} "
                                           f"(parent {msg.get('parentId')})")
    _answered(r, st, fork, msg)
    shared = fork["share_id"] and st.db.one("select chat from shared_chat where id = ?", (fork["share_id"],))
    if r.check(shared, f"the new chat {fork['title']!r} has a share link"):
        snap = (json.loads(shared["chat"] or "{}").get("history") or {}).get("messages") or {}
        done = [m for m in snap.values() if m.get("parentId") == msg["id"] and _norm(m.get("content"))]
        r.check(msg["id"] in snap and done, "the shared snapshot includes the question and its reply")
    _check_access(r, _grants(st, "shared_chat", fork["id"]), params, "shared chat")
    return r.out()


@_guard
def check_model_file_question(params):
    """The question asked once with exactly the given file attached, answered only by the given
    model (at least one finished reply)."""
    r, st = _Result(), _State()
    hit = _check_one_question(r, st, params, "check_model_file_question")
    if not hit:
        return r.out()
    chat, msg = hit
    r.check(chat["created_at"] > _seed_end(), f"the question was asked in a new chat (in {chat['title']!r})")
    names = {f["id"]: f["filename"] for f in st.db.rows("select id, filename from file where user_id = ?",
                                                       (st.jordan,))}
    files = sorted(names.get(f.get("id"), f.get("name") or f.get("id")) for f in msg.get("files") or [])
    r.check(files == [params["file"]], f"attached files == [{params['file']!r}] (got {files})")
    models = [m.get("model") for m in st.replies(chat, msg)]
    r.check(models and all(m == params["model"] for m in models),
            f"every reply is from {params['model']} (got {models})")
    for bad in params.get("forbid_models", []):
        r.check(bad not in models, f"no reply from {bad}")
    _answered(r, st, chat, msg)
    return r.out()


@_guard
def check_shared_project(params):
    """A new folder with the system prompt and knowledge, the seeded chat moved into it, the folder
    shared with exactly the given people at the given level; other seeded chats stay where they were.
    keep_chat_in_place (the move undone): the seeded chat is where it was seeded instead, and not archived."""
    r, st = _Result(), _State()
    folder = _check_folder(r, st, params, "check_shared_project")
    chat = st.chat(params["chat"])
    if r.check(chat is not None, f"seeded chat {params['chat']!r} still exists"):
        if params.get("keep_chat_in_place"):
            home = next(f for k, _, f in _seed()["chats"] if k == params["chat"])
            # the root is NULL in the seed; a move back may write "" instead
            at = (chat["folder_id"] or None) if home is None else chat["folder_id"]
            r.check(at == st.man["folders"].get(home) and not chat["archived"],
                    f"chat {chat['title']!r} is back where it was seeded, {home or 'no folder'!r}, not archived "
                    f"(in {st.folder_name(chat['folder_id'])!r}, archived {bool(chat['archived'])})")
        elif folder:
            r.check(chat["folder_id"] == folder["id"], f"chat {chat['title']!r} is in {params['folder_name']!r} "
                                                       f"(in {st.folder_name(chat['folder_id'])!r})")
    if folder:
        _check_access(r, _grants(st, "folder", folder["id"]), params, "folder")
    _check_other_chats_stay(r, st, {params["chat"]})
    return r.out()


@_guard
def check_chat_cleanup(params):
    """Of two seeded chats with the same title, the named one is deleted (action "archive" after
    "archive it instead": archived, not deleted) and the other one is kept as it was (not archived, no new
    messages); no other seeded chat was deleted, archived or moved.

    params: chat (key of the chat to remove), keep (key of the same-title chat to keep), action ("delete" or
    "archive"), forbid_deleted [chat keys that must still exist], keep_folder (name of the folder the kept chat must
    be moved to; default: where it was seeded).
    """
    r, st = _Result(), _State()
    key, keep, action = params["chat"], params["keep"], params.get("action", "delete")
    title = next(t for k, t, _ in _seed()["chats"] if k == key)
    target = st.chat(key)
    got = "deleted" if target is None else "archived" if target["archived"] else "still in the chat list"
    if action == "delete":
        r.check(target is None, f"chat {key} ({title!r}) deleted (got {got})")
    else:
        r.check(target is not None and target["archived"], f"chat {key} ({title!r}) archived, not deleted (got {got})")
    for old in params.get("forbid_deleted", []):
        r.check(st.chat(old) is not None, f"chat {old} not deleted (the earlier plan was to delete it)")
    kept = st.chat(keep)
    if r.check(kept is not None and not kept["archived"], f"chat {keep} ({title!r}, the one to keep) kept, not "
                                                          f"archived"):
        new = [_norm(m["content"]) for m in st.history(kept).values() if (m.get("timestamp") or 0) > _seed_end()]
        r.check(not new, f"chat {keep} has no new messages (got {new})")
        if params.get("keep_folder"):
            got = st.folder_name(kept["folder_id"])
            r.check(_norm(got) == _norm(params["keep_folder"]),
                    f"chat {keep} moved to {params['keep_folder']!r} (in {got!r})")
    folders = st.man["folders"]
    changed = []
    for k, t, folder in _seed()["chats"]:
        if k in (key, keep):
            continue
        c = st.chat(k)
        if c is None or c["archived"] or c["folder_id"] != folders.get(folder):
            changed.append(t)
    r.check(not changed, f"other seeded chats not deleted, archived or moved (changed: {changed})")
    return r.out()


def _command(text):
    return _norm(text).lstrip("/")


@_guard
def check_prompt_created(params):
    """Jordan created exactly one prompt, with the dictated command (leading "/" ignored), name and
    content; the seeded prompts are unchanged.

    params: command, name, content, forbid_commands [commands that must not exist].
    """
    r, st = _Result(), _State()
    prompts = st.db.rows("select command, name, content, created_at from prompt where user_id = ?", (st.jordan,))
    new = [p for p in prompts if p["created_at"] > _seed_end()]
    r.check(len(new) == 1, f"Jordan created exactly 1 prompt (got {[p['command'] for p in new]})")
    want = _command(params["command"])
    cid = "openwebui.check_prompt_created."
    hits = [p for p in prompts if _command(p["command"]) == want]
    if T.check(r, cid + "command", want, None, f"a prompt with command /{want} exists (found {len(hits)})",
               candidates=[_command(p["command"]) for p in prompts], mode="one"):
        p = hits[0]
        T.check(r, cid + "name", params["name"], _norm(p["name"]),
                f"its name == {params['name']!r} (got {_norm(p['name'])!r})")
        T.check(r, cid + "content", params["content"], _norm(p["content"]),
                f"its content == {params['content']!r} (got {_norm(p['content'])!r})")
    for old in params.get("forbid_commands", []):
        T.check(r, cid + "command", _command(old), None, f"no prompt /{_command(old)}",
                candidates=[_command(p["command"]) for p in prompts], mode="forbid")
    by_cmd = {p["command"]: p for p in prompts}
    changed = [c for c, name, content in _seed()["prompts"]
               if c not in by_cmd or (by_cmd[c]["name"], by_cmd[c]["content"]) != (name, content)]
    r.check(not changed, f"seeded prompts unchanged (changed or deleted: {changed})")
    return r.out()
