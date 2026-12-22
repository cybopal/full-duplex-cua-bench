"""Check that a new note embeds an attachment copied into the vault.

See ``notes_vault`` for the state. An embed is ``![[target]]`` (optionally with ``|size`` or ``#anchor``) or a
Markdown image ``![label](target)``, the target plain or in angle brackets, percent-encoding allowed. Embeds
inside code are not embeds.
"""
from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath
from typing import Any, Iterator, Mapping
from urllib.parse import unquote

from ...matching.text_tiers import MACOS_RULES, text_equal_without_final_period
from .notes_markdown import without_code
from .notes_vault import VAULT_FILES, files_of, initial_files, is_attachment, new_path, note_text
from .registry import Check, check, register

_ANY_EMBED = re.compile(r"!\[\[[^\]]+\]\]|!\[[^\]]*\]\([^)]*\)")
_WORD_GAP = r"[\W_]*"
_SHOWN = 300


def _embeds(text: str, extension: str) -> list[dict[str, Any]]:
    """The embeds of files with ``extension`` in ``text``: ``{"kind": "wiki" | "md", "target", "pos"}``,
    the wiki links first."""
    suffix = r"\." + re.escape(extension)
    wiki = re.compile(r"!\[\[([^\]|#]+" + suffix + r")(?:[|#][^\]]*)?\]\]", re.IGNORECASE)
    image = re.compile(r"!\[[^\]]*\]\((?:<([^>]+" + suffix + r")>|([^)\s]+" + suffix + r"))(?:\s+[^)]*)?\)",
                       re.IGNORECASE)
    found = [{"kind": "wiki", "target": unquote(m.group(1).strip()), "pos": m.start()} for m in wiki.finditer(text)]
    found += [{"kind": "md", "target": unquote((m.group(1) or m.group(2) or "").strip()), "pos": m.start()}
              for m in image.finditer(text)]
    return found


def _resolves(embed: Mapping[str, Any], folder: str, attachments: list[str]) -> bool:
    """Whether an embed's target is one of the vault paths ``attachments``, for a note in ``folder``."""
    target = embed["target"].replace("\\", "/").lstrip("/")
    beside_note = posixpath.normpath(posixpath.join(folder, target))
    if embed["kind"] == "wiki":
        if "/" not in target:
            return any(path.split("/")[-1] == target for path in attachments)
        return (beside_note if target.startswith("./") else posixpath.normpath(target)) in attachments
    return beside_note in attachments or posixpath.normpath(target) in attachments


@register("notes.attachment_embedded")
def attachment_embedded(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A new note with a short body embeds an attachment that was copied into the vault.

    ``<note_check>``      the note ``note`` (or the one new note of its folder with an equal name) has text
    ``<body_check>``      the words of ``body`` occur in the note outside code, and the note without its
                          embeds is ``body`` in the text tier, without a final full stop
    ``<embed_check>``     the note has exactly one embed of a file with the attachment's extension
    ``<copy_check>``      exactly one attachment in the vault has the expected digest
    ``<resolved_check>``  an embed after the body names that attachment: by its file name, by its vault path,
                          or by a path relative to the note's folder

    Parameters: ``note``, ``body``, the five check names, ``attachment`` (``{"digest": name of the parameter
    holding the sha256, "extension", "excluded_prefix"}``, as in ``notes.vault_preserved``) and the parameter
    it names; optionally ``literal_separator_prefixes``.
    """
    vault = files_of(state, VAULT_FILES)
    path = new_path(vault, initial_files(state, VAULT_FILES), params["note"], params)
    entry = vault.get(path) or {}
    raw = note_text(vault, path)
    text = without_code(raw)
    yield check(params["note_check"], bool(entry) and bool(raw.strip()), {"note": bool(entry)})
    body = params["body"]
    found = re.search("(?i)" + _WORD_GAP.join(re.escape(word) for word in body.split()), text)
    body_start = found.start() if found else -1
    yield check(params["body_check"],
                body_start != -1 and text_equal_without_final_period(body, _ANY_EMBED.sub("", raw).strip(),
                                                                     rules=MACOS_RULES),
                {"text": raw[:_SHOWN]})
    embeds = _embeds(text, params["attachment"]["extension"])
    yield check(params["embed_check"], len(embeds) == 1, {"embeds": embeds})
    digest = params[params["attachment"]["digest"]]
    copies = [name for name, info in vault.items() if is_attachment(name, params) and info.get("sha256") == digest]
    yield check(params["copy_check"], len(copies) == 1, {"matching": copies})
    folder = str(PurePosixPath(params["note"]).parent)
    resolved = any(_resolves(embed, folder, copies) and body_start != -1 and embed["pos"] > body_start
                   for embed in embeds)
    yield check(params["resolved_check"], resolved, {"attachments": copies, "body_start": body_start})
