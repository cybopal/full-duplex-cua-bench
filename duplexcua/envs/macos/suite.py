"""Batch integration for isolated development trials on a single Mac."""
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
from .provider import HostUnavailable, LumeProvider
from .service import GuestMismatch

UNAVAILABLE = ("the macOS suite cannot be run with this release. You can prepare a seed, check the "
               "environment, list items and score recorded trials. See docs/environments/macos.md")


class MacosRuntime:
    """The macOS suite for the batch driver (:class:`duplexcua.runner.batch.SuiteRuntime`)."""

    profile = MACOS_PROFILE
    fatal = (GuestMismatch, HostUnavailable)

    def __init__(self, *, deployment=None, bases=None, dataset=None, source="human", deny=()) -> None:
        if deployment is None or dataset is None:
            raise SuiteUnavailable(UNAVAILABLE)
        self.deployment = deployment
        self.dataset, self.source = Path(dataset), source
        self.bases = load_plans(self.dataset) if bases is None else bases
        self.deny = tuple(deny)

    def identity(self):
        return {key: self.deployment[key] for key in ("origin", "service_digest")}

    def apps(self, card):
        keys = [card["task_id"]]
        if card["type"] in ("switch", "insert"):
            raise SuiteUnavailable("paired macOS setup is not yet supported")
        missing = [key for key in keys if key not in self.bases]
        if missing:
            raise SuiteUnavailable(f"missing setup plans for {', '.join(missing)}")
        return tuple(self.bases[key]["app"] for key in keys)

    def environment(self, card, policy):
        config = self.deployment
        provider = LumeProvider(seed=config["seed"], identity=Path(config["identity"]),
                                known_hosts=Path(config["known_hosts"]), host_alias=config["host_alias"])
        target = None
        if card.get("macos", {}).get("extra_collect") is not None:
            path = self.dataset / "tasks/macos/scoring/new_file_targets.json"
            target = json.loads(path.read_bytes()).get(card["item_id"])
        return MacEnvironment(provider, config["service_digest"], card, self.bases, deny=self.deny, file_target=target)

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
