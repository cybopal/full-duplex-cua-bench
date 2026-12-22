"""The browser-tool interface: which tools an agent may call, how it must name elements, and how much of a page
it sees.

An :class:`Interface` applies one :class:`Profile` to a tool call: it filters the tools the server lists, rejects
element targets that are not snapshot references, expands and caps the result, makes sure the result carries a
page snapshot, and re-takes a snapshot that still shows a loading page.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Iterator, Mapping, Sequence

from duplexcua.api import ToolSpec
from duplexcua.envs.web import snapshot as S

# Discrete page actions only: no code execution, files, network inspection or screenshots.
ALLOWED_TOOLS = (
    "browser_click", "browser_type", "browser_fill_form", "browser_select_option", "browser_press_key",
    "browser_hover", "browser_navigate", "browser_navigate_back", "browser_handle_dialog",
    "browser_wait_for", "browser_find", "browser_snapshot",
)
# Calls whose own result is the observation: no snapshot is taken after them.
OBSERVATION_TOOLS = ("browser_find", "browser_snapshot")
SNAPSHOT_TOOL = "browser_snapshot"
GENERIC_LOADING_MARKERS = ("Loading…",)

SETTLE_S = 5.0  # how long a call waits for a loading page to finish rendering
SETTLE_POLL_S = 0.25  # pause before each new snapshot while the page is loading
REF = re.compile(r"(f\d+)?e\d+")  # snapshot references: e123, or f1e9 inside a frame
SELECTOR_DOC = "Exact target element reference from the page snapshot, or a unique element selector"
REF_DOC = "Exact target element reference from the page snapshot"

ToolCaller = Callable[[str, dict], Awaitable[tuple[str, bool]]]  # (tool, arguments) -> (result text, is error)


@dataclass(frozen=True)
class Profile:
    """One browser-tool interface.

    ``snapshot_chars``  page snapshots are cut at this many characters.
    ``tools``           the tools offered to the agent, in this order.
    ``harness_fixes``   a file chooser opened by a click is closed, and a navigation that never finishes is
                        cleared, by the executor.
    ``ref_only``        element targets must be snapshot references; selectors are rejected before they reach
                        the browser and the tool descriptions do not mention them.
    ``click_fallback``  a click on a checkbox or radio that its own label or box intercepts is made with the
                        mouse at the same point.
    """

    snapshot_chars: int
    tools: tuple[str, ...]
    harness_fixes: bool
    ref_only: bool
    click_fallback: bool


PROFILES: Mapping[str, Profile] = {
    # The benchmark interface. No code execution, screenshots, network inspection or file upload; selectors
    # would reach elements the accessibility tree does not expose.
    "refs": Profile(snapshot_chars=40000, tools=ALLOWED_TOOLS + ("browser_drag", "browser_tabs"),
                    harness_fixes=True, ref_only=True, click_fallback=True),
}
DEFAULT_PROFILE = "refs"


def unknown_tool_error(name: str) -> str:
    return f"{S.ERROR_HEADER}\nunknown tool {name}"


def invalid_arguments_error(reason: object) -> str:
    return f"{S.ERROR_HEADER}\ninvalid JSON arguments: {reason}"


def _targets(args: Any) -> Iterator[tuple[str, Any]]:
    """``(key, value)`` of every element-target argument, at any depth (``target``, ``startTarget``,
    ``fields[].target``, ...)."""
    if isinstance(args, dict):
        for key, value in args.items():
            if key.lower().endswith("target") and not isinstance(value, (dict, list)):
                yield key, value
            else:
                yield from _targets(value)
    elif isinstance(args, list):
        for value in args:
            yield from _targets(value)


def _replace_strings(obj: Any, old: str, new: str) -> Any:
    if isinstance(obj, dict):
        return {key: _replace_strings(value, old, new) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_replace_strings(value, old, new) for value in obj]
    return obj.replace(old, new) if isinstance(obj, str) else obj


class Interface:
    """A :class:`Profile` applied to one application."""

    def __init__(self, profile: str = DEFAULT_PROFILE, app: Any = None, markers: Iterable[str] = ()) -> None:
        """``app`` may define ``is_loading(snapshot) -> bool``; otherwise a snapshot that contains one of
        ``markers`` is a page that is still loading."""
        self.name = profile
        self.profile = PROFILES[profile]
        self.markers = tuple(markers)
        self.app_is_loading: Callable[[str], bool] | None = getattr(app, "is_loading", None)

    def filter_tools(self, listed: Sequence[ToolSpec]) -> tuple[ToolSpec, ...]:
        """The listed tools the profile offers, in profile order. Under ``ref_only`` their descriptions and
        schemas ask for snapshot references only."""
        by_name = {spec.name: spec for spec in listed}
        kept = [by_name[name] for name in self.profile.tools if name in by_name]
        if not self.profile.ref_only:
            return tuple(kept)
        return tuple(ToolSpec(spec.name, spec.description.replace(SELECTOR_DOC, REF_DOC),
                              _replace_strings(spec.parameters, SELECTOR_DOC, REF_DOC))
                     for spec in kept)

    def check_targets(self, args: Any) -> str | None:
        """The error text for a call whose element target is not a snapshot reference, else None. Always None
        for a profile without ``ref_only``."""
        if not self.profile.ref_only:
            return None
        for key, value in _targets(args):
            if not (isinstance(value, str) and REF.fullmatch(value.strip())):
                return (f"{S.ERROR_HEADER}\nInvalid {key} {value!r}: use an element reference exactly as it "
                        f"appears in the page snapshot ([ref=...]). CSS selectors are not supported.")
        return None

    def inline_snapshot(self, text: str, cwd: str | Path, with_snapshot: bool = True) -> str:
        """:func:`duplexcua.envs.web.snapshot.inline_snapshot` with the profile's snapshot limit."""
        return S.inline_snapshot(text, cwd, with_snapshot, limit=self.profile.snapshot_chars)

    def loading(self, text: str) -> bool:
        """Whether the snapshot in ``text`` shows a page that has not rendered yet."""
        if not S.has_snapshot(text):
            return False
        snapshot = text.split(S.SNAPSHOT_HEADER, 1)[1]
        if self.app_is_loading is not None:
            return self.app_is_loading(snapshot)
        return any(marker in snapshot for marker in self.markers)

    async def settle(self, text: str, call: ToolCaller, cwd: str | Path, timeout: float) -> str:
        """While the snapshot in ``text`` is loading, take a new one, for at most ``timeout`` seconds. The
        part of ``text`` before its page state is kept."""
        if not self.loading(text):
            return text
        head = re.split(rf"{S.PAGE_HEADER}|{S.SNAPSHOT_HEADER}", text, maxsplit=1)[0].rstrip()
        deadline = time.monotonic() + timeout
        while self.loading(text) and time.monotonic() < deadline:
            await asyncio.sleep(SETTLE_POLL_S)
            snapshot, _ = await call(SNAPSHOT_TOOL, {})
            text = (head + "\n" if head else "") + self.inline_snapshot(snapshot, cwd)
        return text

    async def run_call(self, name: str, arguments: Any, names: Iterable[str],
                       act: Callable[[dict], Awaitable[str]], call: ToolCaller, cwd: str | Path,
                       settle_timeout: float = SETTLE_S) -> str:
        """One model tool call, as the model sees its result.

        Arguments that are not a JSON object and tools not in ``names`` give an error text without ``act``
        being called; otherwise ``act(args)`` runs the call and returns its result. The result is expanded
        and capped. When it has no snapshot (and the tool is not itself an observation), one is taken through
        ``call`` and appended; a snapshot that shows a loading page is re-taken through ``call``.
        """
        try:
            args = S.parse_arguments(arguments)
        except ValueError as exc:
            text = invalid_arguments_error(exc)
        else:
            text = await act(args) if name in names else unknown_tool_error(name)
        text = S.cap_result(self.inline_snapshot(text, cwd))
        if not S.has_snapshot(text) and name not in OBSERVATION_TOOLS:
            snapshot, _ = await call(SNAPSHOT_TOOL, {})
            text += "\n" + self.inline_snapshot(snapshot, cwd)
        return await self.settle(text, call, cwd, settle_timeout)
