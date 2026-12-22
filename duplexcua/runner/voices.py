"""Which clip library speaks each item.

Every card names the synthetic voice of its user (``user_voice``). On the human track the dataset assigns each
item a recorded speaker instead:

  manifests/<suite>/voices.csv        lang, entry_id, human_voice, synth_voice
  manifests/<suite>/voice_pins.json   {speaker: reference digest of its library}
  audio/<suite>/<synthetic|human>/<voice>/    the clip libraries

The binding is computed from these files for every run; cards are never rewritten. A run records the digests
of the two manifests so that a resumed run is known to use the same assignment.
"""
from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

VOICES = ("synthetic", "human")
ASSIGNMENT_FILE = "manifests/{suite}/voices.csv"
PINS_FILE = "manifests/{suite}/voice_pins.json"
LIBRARY_DIR = "audio/{suite}/{voice}/{name}"
ASSIGNMENT_COLUMNS = ("lang", "entry_id", "human_voice", "synth_voice")


class VoiceError(ValueError):
    """The dataset's voice files do not cover the selected items."""


@dataclass(frozen=True)
class VoiceBinding:
    """``libraries``: the clip library directory of every selected item. ``record``: what the plan stores."""

    voice: str
    libraries: Mapping[str, Path]
    record: Mapping[str, Any] = field(default_factory=dict)


def opening_texts(card: Mapping[str, Any]) -> list[str]:
    """The lines of a card's opening, in order (a block spoken with pauses contributes each segment)."""
    return [segment["text"] for item in card["opening"] for segment in (item.get("segments") or [item])]


def _library(root: Path, suite: str, voice: str, name: Any, item_id: str) -> Path:
    if not isinstance(name, str) or not name or "/" in name or name.startswith("."):
        raise VoiceError(f"{item_id}: invalid voice name {name!r}")
    path = root / LIBRARY_DIR.format(suite=suite, voice=voice, name=name)
    if not path.is_dir():
        raise VoiceError(f"{item_id}: the clip library {path} is missing. Fetch the complete dataset "
                         f"(duplexcua fetch), or choose the other voice track")
    return path


def bind_voices(root: str | Path, suite: str, language: str, voice: str, cards: Mapping[str, Mapping[str, Any]],
                item_ids: Iterable[str]) -> VoiceBinding:
    """The clip library of each of ``item_ids``. ``cards`` are all cards of the suite and language.

    On the human track the assignment must cover exactly the cards of the language, agree with every card's
    synthetic voice, and every speaker used must have a complete library whose reference digest is the pinned
    one.
    """
    root, item_ids = Path(root), list(item_ids)
    if voice not in VOICES:
        raise VoiceError(f"voice must be one of {', '.join(VOICES)}")
    if voice == "synthetic":
        return VoiceBinding(voice, {i: _library(root, suite, voice, cards[i].get("user_voice"), i)
                                    for i in item_ids})
    mapping_path, pins_path = root / ASSIGNMENT_FILE.format(suite=suite), root / PINS_FILE.format(suite=suite)
    for path in (mapping_path, pins_path):
        if not path.is_file():
            raise VoiceError(f"the human voice track needs {path}, which the dataset directory does not have. "
                             f"Get the complete dataset with: duplexcua fetch")
    raw_mapping, raw_pins = mapping_path.read_bytes(), pins_path.read_bytes()
    reader = csv.DictReader(raw_mapping.decode("utf-8").splitlines())
    if not set(ASSIGNMENT_COLUMNS) <= set(reader.fieldnames or ()):
        raise VoiceError(f"{mapping_path}: expected the columns {', '.join(ASSIGNMENT_COLUMNS)}")
    rows = [row for row in reader if row["lang"] == language]
    assignment = {row["entry_id"]: row for row in rows}
    if len(assignment) != len(rows) or set(assignment) != set(cards):
        raise VoiceError(f"{mapping_path}: the {language} assignment does not cover exactly the {language} items "
                         f"of the dataset; the dataset directory is inconsistent. Fetch it again with: duplexcua fetch")
    pins = json.loads(raw_pins)
    libraries = {}
    for item_id in item_ids:
        row = assignment[item_id]
        if cards[item_id].get("user_voice") != row["synth_voice"]:
            raise VoiceError(f"{item_id}: the voice assignment does not match the item card")
        libraries[item_id] = _library(root, suite, voice, row["human_voice"], item_id)
    for library in sorted(set(libraries.values())):
        try:
            manifest = json.loads((library / "manifest.json").read_bytes())
        except (OSError, ValueError):
            manifest = {}
        if (manifest.get("source") != "human" or manifest.get("complete") is not True
                or manifest.get("user_ref_sha256") != pins.get(library.name)
                or not (library / "manifest.jsonl").is_file()):
            raise VoiceError(f"the human clip library {library} is incomplete or is not the pinned recording; "
                             f"fetch the dataset again with: duplexcua fetch")
    return VoiceBinding(voice, libraries, {"assignment_sha256": hashlib.sha256(raw_mapping).hexdigest(),
                                           "pins_sha256": hashlib.sha256(raw_pins).hexdigest()})
