"""Protocol registry: maps the ``protocol`` of a model profile to its session class.

A model profile is a flat mapping, for example ``{"protocol": "openai_realtime", "model": "gpt-realtime-2.1"}``.
Third-party adapters register themselves with :func:`register`.
"""
from __future__ import annotations

from importlib import import_module
from typing import Any, Callable, Mapping

from ..api import AgentSession, FrameLog, PlaybackProbe

SessionFactory = Callable[..., AgentSession]
_REGISTRY: dict[str, tuple[SessionFactory, Callable[[Mapping[str, Any]], None] | None]] = {}


def register(protocol: str, factory: SessionFactory,
             validate: Callable[[Mapping[str, Any]], None] | None = None) -> None:
    """Register ``factory(profile, *, frame_log, playback_probe) -> AgentSession`` for ``protocol``. ``validate``
    raises ``ValueError`` for a profile the protocol cannot run."""
    _REGISTRY[protocol] = (factory, validate)


def protocols() -> tuple[str, ...]:
    _load_builtin()
    return tuple(sorted(_REGISTRY))


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Check a model profile; raises ``ValueError`` with the reason."""
    _load_builtin()
    protocol = profile.get("protocol") if isinstance(profile, Mapping) else None
    if protocol not in _REGISTRY:
        raise ValueError(f"unknown voice protocol {protocol!r}; known: {', '.join(sorted(_REGISTRY))}")
    validate = _REGISTRY[protocol][1]
    if validate:
        validate(profile)


def create_session(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                   playback_probe: PlaybackProbe | None = None) -> AgentSession:
    """The session for a model profile."""
    validate_profile(profile)
    return _REGISTRY[profile["protocol"]][0](profile, frame_log=frame_log, playback_probe=playback_probe)


# Built-in protocols: registry key -> module (relative to this package) with PROTOCOL, create, validate_profile.
_BUILTIN = {"openai_realtime": "realtime.openai", "cascade": "reference.cascade",
            "delegating_realtime": "realtime.gpt_live", "gemini_live": "realtime.gemini",
            "grok": "realtime.grok", "nemotron": "realtime.nemotron", "omni": "reference.omni",
            "qwen_live": "realtime.qwen_live", "qwen_realtime": "realtime.qwen",
            "seeduplex": "realtime.seeduplex"}


def _load_builtin() -> None:
    for protocol, module_name in _BUILTIN.items():
        if protocol not in _REGISTRY:
            module = import_module(f"{__package__}.{module_name}")
            register(module.PROTOCOL, module.create, module.validate_profile)
