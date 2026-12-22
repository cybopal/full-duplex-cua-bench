"""Prompt assembly shared by sessions and the trial runner.

Prompt texts are data of a platform, one JSON file per language (for the Web suite:
``duplexcua/envs/web/prompts/<language>.json``). This module loads such a file and composes the texts; it holds
no prompt text itself.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from importlib import resources
from typing import Any, Mapping

from ..api import ToolSpec

FINISH_TOOL_NAME = "finish_task"


@dataclass(frozen=True)
class PromptSet:
    """The prompt texts of one platform and language.

    ``instructions`` is an ordered list of named parts whose texts are joined.
    """

    language: str
    instructions: tuple[tuple[str, str], ...]
    page_note: str
    page_open: str
    finish_tool: Mapping[str, Any]
    finish_pending: str
    finish_ask_open: str
    call_running: str
    user_nudge: str
    include_context: bool = True
    tool_descriptions: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    protocol_options: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    messages: Mapping[str, str] = field(default_factory=dict)

    def tools_for(self, protocol: str, tools: tuple[ToolSpec, ...]) -> tuple[ToolSpec, ...]:
        """Apply platform descriptions without mutating the environment's tool catalog."""
        overrides = self.tool_descriptions.get(protocol, self.tool_descriptions.get("*", {}))
        return tuple(replace(t, description=overrides[t.name]) if t.name in overrides else t for t in tools)

    def system_instructions(self, context: str) -> str:
        """The system instructions: the context line, then the parts."""
        return (f"{context}\n" if self.include_context else "") + "".join(text for _, text in self.instructions)

    def start_observation(self, url: str, observation: str) -> str:
        """The text that presents the start page to the model."""
        return self.page_note + self.page_open.format(url=url) + observation

    def finish_tool_spec(self) -> ToolSpec:
        """The tool the agent calls to declare the task complete."""
        return ToolSpec(FINISH_TOOL_NAME, self.finish_tool["description"], self.finish_tool["parameters"])


def load_prompts(package: str, language: str) -> PromptSet:
    """Load ``<language>.json`` from the data package ``package`` (for example ``duplexcua.envs.web.prompts``)."""
    try:
        raw = json.loads(resources.files(package).joinpath(f"{language}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"no {language!r} prompts in {package}") from None
    return PromptSet(language=language,
                     instructions=tuple((part["name"], part["text"]) for part in raw["instructions"]),
                     page_note=raw["page_note"], page_open=raw["page_open"], finish_tool=raw["finish_tool"],
                     finish_pending=raw["finish_pending"], finish_ask_open=raw["finish_ask_open"],
                     call_running=raw["call_running"], user_nudge=raw["user_nudge"],
                     include_context=raw.get("include_context", True),
                     tool_descriptions=raw.get("tool_descriptions", {}),
                     protocol_options=raw.get("protocol_options", {}), messages=raw.get("messages", {}))
