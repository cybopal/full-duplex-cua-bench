"""Batch integration for isolated scored trials on a single Mac."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import json

from duplexcua.api import SuiteUnavailable
from duplexcua.runner.remote import voice_process

from .clips import ManifestClips
from .env import MacEnvironment
from .plans import load_plans
from .profile import MACOS_PROFILE
from .prerequisite import reader_rule
from .provider import HostUnavailable, LumeProvider
from .service import GuestMismatch


def setup_problem(card, bases, tasks=None):
    """Preflight the entire selection before opening any model session."""
    if card["task_id"] not in bases:
        return "missing setup plan"
    if card["type"] in ("switch", "insert"):
        other = card["expect"]["to_task"]
        if other not in bases:
            return "missing paired setup plan"
        if bases[other]["app"] != bases[card["task_id"]]["app"]:
            return "paired setup requires one application"
    if any(ev["trigger"].get("require_prerequisite") for ev in card.get("events", ())):
        try:
            reader_rule(card, (tasks or {})[card["task_id"]])
        except (KeyError, ValueError, TypeError):
            return "missing prerequisite reader"
    return None


class MacosRuntime:
    """The macOS suite for the batch driver (:class:`duplexcua.runner.batch.SuiteRuntime`)."""

    profile = MACOS_PROFILE
    fatal = (GuestMismatch, HostUnavailable)

    def __init__(self, *, deployment, dataset, bases=None, source="human", deny=()) -> None:
        self.deployment = deployment
        self.dataset, self.source = Path(dataset), source
        self.bases = load_plans(self.dataset) if bases is None else bases
        self.deny = tuple(deny)
        self._tasks = None

    def reader_tasks(self, card):
        if any(ev["trigger"].get("require_prerequisite") for ev in card.get("events", ())):
            if self._tasks is None:
                from duplexcua.tasks import Dataset
                self._tasks = Dataset(self.dataset).base_tasks("macos")
            return self._tasks
        return {}

    def identity(self):
        return {key: self.deployment[key] for key in ("origin", "service_digest")}

    def apps(self, card):
        problem = setup_problem(card, self.bases, self.reader_tasks(card))
        if problem:
            raise SuiteUnavailable(f"{card['task_id']}: {problem}")
        return (self.bases[card["task_id"]]["app"],)

    def environment(self, card, policy):
        config = self.deployment
        provider = LumeProvider(seed=config["seed"], identity=Path(config["identity"]),
                                known_hosts=Path(config["known_hosts"]), host_alias=config["host_alias"])
        target = None
        if card.get("macos", {}).get("extra_collect") is not None:
            path = self.dataset / "tasks/macos/scoring/new_file_targets.json"
            target = json.loads(path.read_bytes()).get(card["item_id"])
        reader = reader_rule(card, self.reader_tasks(card).get(card["task_id"]))
        return MacEnvironment(provider, config["service_digest"], card, self.bases, deny=self.deny, file_target=target,
                              reader=reader)

    @asynccontextmanager
    async def voice_context(self, session_factory, item_id, directory, work):
        clips = ManifestClips.from_dataset(self.dataset, self.source, item_id)
        if Path(directory).resolve() != clips.directory.resolve():
            raise ValueError("voice directory does not match the clip manifest")
        async with voice_process(session_factory, self.profile.audio, clips.resolve, work) as link:
            yield link, clips

    async def restore(self, apps):
        # Each environment already disposed of its private clone.
        pass
