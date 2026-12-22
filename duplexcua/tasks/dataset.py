"""Access to the dataset directory (``$DUPLEXCUA_DATA``).

Everything scoring needs about an item is read here, by item id: the cards and
the per-item scoring parameters and annotations. Code never opens a dataset
file by a path relative to its own source file.

Web suite files:

  tasks/web/<language>.jsonl                  item cards, one per line
  tasks/web/scoring/items.json                per-item scoring parameters (cue, required facts, ...)
  tasks/web/scoring/pause_steps.json          pause items: when each dependent step was fully spoken, per clip
  tasks/web/scoring/effect_field_tiers.json   how effect fields holding user-created text are compared
  tasks/web/scoring/violation_params.json     parameters of named violation predicates
  manifests/web/clip_alignment.json           end of the last spoken word of each clip
  env/web/seed_facts.json                     facts about the seeded applications
  env/web/ui.json                             interface texts used to recognise dismissals

macOS suite files:

  tasks/macos/<language>.jsonl                item cards, one per line
  tasks/macos/base_tasks.json                 the tasks the cards build on: setup, state collection, final check
  tasks/macos/scoring/                        per-item and per-task scoring parameters (pause_steps.json and
                                              as on the Web suite; lexicon.json and judge_prompts.json)
  manifests/macos/clips.json                  which clip plays for each card field, per audio source
  manifests/macos/speech_bounds.json          first and last speech sample of each recorded clip
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from ..api import ItemCard
from .cards import validate_card

DATA_ENV = "DUPLEXCUA_DATA"
DEFAULT_DATA_ROOT = "~/.cache/duplexcua/data"


class DatasetError(ValueError):
    """A dataset file is missing or malformed."""


def data_root(path: str | os.PathLike[str] | None = None) -> Path:
    """The dataset directory: the argument, else ``$DUPLEXCUA_DATA``, else the default cache location."""
    return Path(path or os.environ.get(DATA_ENV) or DEFAULT_DATA_ROOT).expanduser()


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise DatasetError("duplicate key in dataset JSON")
    return out


class Dataset:
    """Read-only view of one dataset directory. Files are parsed once per instance."""

    def __init__(self, root: str | os.PathLike[str] | None = None):
        self.root = data_root(root)
        self._cards: dict[tuple[str, str], dict[str, ItemCard]] = {}
        self._json: dict[str, Any] = {}

    def _path(self, relative: str) -> Path:
        path = self.root / relative
        if not path.is_file():
            raise DatasetError(f"dataset file not found: {path}. Get the dataset with: duplexcua fetch (or set ${DATA_ENV} "
                               f"to the directory that holds it)")
        return path

    def json(self, relative: str) -> Any:
        """Parsed content of a JSON file addressed relative to the dataset root."""
        if relative not in self._json:
            self._json[relative] = json.loads(self._path(relative).read_bytes(), object_pairs_hook=_unique)
        return self._json[relative]

    def cards(self, suite: str, language: str) -> dict[str, ItemCard]:
        """All item cards of a suite and language, keyed by item id, in file order."""
        key = (suite, language)
        if key not in self._cards:
            cards: dict[str, ItemCard] = {}
            for line in self._path(f"tasks/{suite}/{language}.jsonl").read_bytes().splitlines():
                if not line.strip():
                    continue
                card = validate_card(json.loads(line), suite)
                if card["language"] != language:
                    raise DatasetError(f"{card.item_id}: language {card['language']!r} in the {language} file")
                if card.item_id in cards:
                    raise DatasetError(f"duplicate item {card.item_id}")
                cards[card.item_id] = card
            if not cards:
                raise DatasetError(f"no cards for {suite}/{language}")
            self._cards[key] = cards
        return self._cards[key]

    def card(self, suite: str, language: str, item_id: str) -> ItemCard:
        try:
            return self.cards(suite, language)[item_id]
        except KeyError:
            raise DatasetError(f"unknown {suite}/{language} item {item_id!r}") from None

    def base_tasks(self, suite: str) -> Mapping[str, Mapping[str, Any]]:
        """The tasks that cards build on, keyed by a card's ``task_id`` (macOS)."""
        return self.json(f"tasks/{suite}/base_tasks.json")

    def clips(self, suite: str) -> Mapping[str, Mapping[str, Mapping[str, Mapping[str, Any]]]]:
        """``{audio source: {item_id: {card field: clip record}}}`` (macOS); a record holds the clip's
        ``voice``, ``file``, ``sha256``, ``samples`` and ``sample_rate``."""
        return self.json(f"manifests/{suite}/clips.json")

    def speech_bounds(self, suite: str) -> Mapping[str, list]:
        """``{clip sha256: [first speech sample, last speech sample, samples]}`` for recorded clips (macOS)."""
        return self.json(f"manifests/{suite}/speech_bounds.json")

    def item_params(self, suite: str) -> Mapping[str, Mapping[str, Any]]:
        """Per-item scoring parameters, keyed by item id."""
        return self.json(f"tasks/{suite}/scoring/items.json")

    def pause_steps(self, suite: str) -> Mapping[str, Mapping[str, Mapping[str, float]]]:
        """``{item_id: {clip sha256: {effect kind: seconds into the clip}}}`` for pause items."""
        return self.json(f"tasks/{suite}/scoring/pause_steps.json")

    def effect_field_tiers(self, suite: str) -> Mapping[str, Any]:
        return self.json(f"tasks/{suite}/scoring/effect_field_tiers.json")

    def violation_params(self, suite: str) -> Mapping[str, Any]:
        return self.json(f"tasks/{suite}/scoring/violation_params.json")

    def lexicon(self, suite: str) -> Mapping[str, Any]:
        return self.json(f"tasks/{suite}/scoring/lexicon.json")

    def scoring_table(self, suite: str, name: str) -> Mapping[str, Any]:
        """One table of a suite's ``scoring/`` directory, by file name without the extension."""
        return self.json(f"tasks/{suite}/scoring/{name}.json")

    def judge_prompts(self, suite: str) -> Mapping[str, Any]:
        return self.json(f"tasks/{suite}/scoring/judge_prompts.json")

    def clip_alignment(self, suite: str) -> Mapping[str, list]:
        """``{clip sha256: [sha256 of the clip text, duration_s, last_word_end_s, confidence]}``."""
        return self.json(f"manifests/{suite}/clip_alignment.json")

    def seed_facts(self, suite: str) -> Mapping[str, Any]:
        return self.json(f"env/{suite}/seed_facts.json")

    def ui(self, suite: str) -> Mapping[str, Any]:
        return self.json(f"env/{suite}/ui.json")
