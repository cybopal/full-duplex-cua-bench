"""Model profiles and judge profiles: the files that say which model to evaluate and how to reach it.

A model profile is a YAML or JSON file, one flat mapping for every protocol::

    name: my-model               # optional label used in reports (default: the model id)
    protocol: openai_realtime    # how the benchmark talks to the model (list them: duplexcua doctor --protocols)
    model: my-model-id
    endpoint: wss://host/v1/realtime    # where the model is served, when the protocol needs it
    api_key_env: MY_MODEL_API_KEY       # NAME of the environment variable that holds the API key
    auth_header: Authorization          # optional: the header that carries the key ...
    auth_format: "Bearer {key}"         # ... and its value, with {key} where the key goes
    headers:                            # optional extra request headers (stored with the run: no secrets)
      X-Project: demo
    item_cost_cap_usd: 1.5              # optional: a trial that costs more ends there and is scored
    output_voice: alloy                 # any further field is an option of the protocol

No secret is ever written in a profile: the key is named, and read from the environment when a session starts.
This module consumes ``name`` and ``item_cost_cap_usd``; every other field is passed to the protocol, which decides
whether it is acceptable (:func:`duplexcua.agents.registry.validate_profile`) and names the fields it takes.

A judge profile describes an OpenAI-compatible chat-completions endpoint: ``endpoint``, ``model``,
``api_key_env``, optional ``headers``, ``mode`` (``live`` or ``cache``), ``expect_response_model``,
``timeout_s``, ``omit_request_fields`` and ``token_limit_field``.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from duplexcua.agents import registry
from duplexcua.api import AgentSession, PlatformProfile
from duplexcua.scoring.judge import (DEFAULT_API_KEY_ENV, OPTIONAL_REQUEST_FIELDS, TOKEN_LIMIT_FIELDS, JudgeConfig,
                                     read_judge_record)

JUDGE_FIELDS = ("endpoint", "model", "api_key_env", "headers", "mode", "expect_response_model", "timeout_s",
                "omit_request_fields", "token_limit_field")
JUDGE_FILE_MODES = ("live", "cache")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
LABEL = re.compile(r"[\w][\w.+:/@-]*")
HEADER_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")
ITEM_CAP_FIELD = "item_cost_cap_usd"
PLACEHOLDER_HOST_SUFFIXES = (".example", ".invalid", ".test")
BARE_HOST = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+\.?")


class ProfileError(ValueError):
    """A profile file is missing, unreadable or does not follow the schema."""


def read_mapping(path: str | os.PathLike[str], what: str) -> dict[str, Any]:
    """The mapping in a YAML or JSON file (by extension; ``.json`` is JSON, anything else YAML)."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProfileError(f"cannot read the {what} {path}: {exc.strerror or exc}") from None
    as_json = path.suffix.lower() == ".json"
    try:
        if as_json:
            data = json.loads(text)
        else:
            import yaml

            data = yaml.safe_load(text)
    except Exception as exc:  # the parsers' own error types
        raise ProfileError(f"{path} is not valid {'JSON' if as_json else 'YAML'}: "
                           f"{str(exc).splitlines()[0]}") from None
    if not isinstance(data, dict) or not all(isinstance(key, str) for key in data):
        raise ProfileError(f"{path}: a {what} is a mapping of field names to values")
    return data


def _fields(data: Mapping[str, Any], allowed: tuple[str, ...], path: Path, what: str) -> None:
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise ProfileError(f"{path}: unknown {what} field(s) {', '.join(unknown)}. Fields: {', '.join(allowed)}")


def _text(data: Mapping[str, Any], name: str, path: Path, required: bool = False) -> str | None:
    value = data.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ProfileError(f"{path}: {name!r} must be a non-empty string")
    return value


def _env_name(data: Mapping[str, Any], path: Path) -> str | None:
    name = _text(data, "api_key_env", path)
    if name is not None and not ENV_NAME.fullmatch(name):
        raise ProfileError(f"{path}: api_key_env is the NAME of an environment variable (for example "
                           f"MY_MODEL_API_KEY), not the key itself. Write the name there and export the key under it: the "
                           f"profile is copied into every run directory, so a key in it would be stored with the results")
    return name


def _headers(data: Mapping[str, Any], path: Path) -> dict[str, str]:
    headers = data.get("headers") or {}
    if not isinstance(headers, dict) or not all(isinstance(k, str) and HEADER_NAME.fullmatch(k)
                                                and isinstance(v, str) and v for k, v in headers.items()):
        raise ProfileError(f"{path}: headers must map header names to non-empty strings")
    return dict(headers)


def is_placeholder(value: Any) -> bool:
    """Whether a profile value is a URL or a host name of a documentation host (``*.example`` and the
    like)."""
    if not isinstance(value, str):
        return False
    try:
        host = value if BARE_HOST.fullmatch(value) else (urlsplit(value).hostname or "")
    except ValueError:
        return False
    return host.rstrip(".").endswith(PLACEHOLDER_HOST_SUFFIXES)


@dataclass(frozen=True)
class ModelProfile:
    """A validated model profile. ``fields`` is the flat mapping the protocol takes (everything in the file
    except ``name`` and the cost cap); ``warnings`` are things worth telling the user that do not stop a run.
    ``reports_cost``: the session knows its prices. ``item_cost_cap_usd``: the cost cap of one trial, None for
    the platform's own."""

    path: Path
    name: str
    fields: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    reports_cost: bool = False
    item_cost_cap_usd: float | None = None

    @property
    def protocol(self) -> str:
        return self.fields["protocol"]

    @property
    def model(self) -> str:
        return self.fields["model"]

    @property
    def api_key_env(self) -> str | None:
        return self.fields.get("api_key_env")

    def public(self) -> dict[str, Any]:
        """What a run records about the profile. It holds the name of the key variable, never the key."""
        return {"name": self.name, **self._recorded()}

    def _recorded(self) -> dict[str, Any]:
        cap = {} if self.item_cost_cap_usd is None else {ITEM_CAP_FIELD: self.item_cost_cap_usd}
        return {**self.fields, **cap}

    def platform_profile(self, profile: PlatformProfile) -> PlatformProfile:
        """``profile`` with the cost cap this model profile sets, if it sets one."""
        if self.item_cost_cap_usd is None:
            return profile
        return replace(profile, budget=replace(profile.budget, trial_cap_usd=self.item_cost_cap_usd))

    def digest(self) -> str:
        """SHA-256 of the profile's canonical JSON (without the label)."""
        return hashlib.sha256(json.dumps(self._recorded(), sort_keys=True, separators=(",", ":"),
                                         ensure_ascii=False).encode()).hexdigest()

    def create_session(self, **options: Any) -> AgentSession:
        """A new session for this profile."""
        return registry.create_session(self.fields, **options)


def load_model_profile(path: str | os.PathLike[str]) -> ModelProfile:
    """Read and validate a model profile. Raises :class:`ProfileError` with a message that says what to
    change."""
    path = Path(path)
    data = read_mapping(path, "model profile")
    protocol = _text(data, "protocol", path)
    if protocol is None or protocol not in registry.protocols():
        raise ProfileError(f"{path}: set protocol to one of: {', '.join(registry.protocols())}")
    model = _text(data, "model", path, required=True)
    name = _text(data, "name", path) or model
    if not LABEL.fullmatch(name):
        raise ProfileError(f"{path}: name may contain letters, digits and . + : / @ - only"
                           + ("" if "name" in data else " (set name: the model id cannot serve as the label)"))
    _env_name(data, path)
    if data.get("headers") is not None:
        _headers(data, path)
    if "options" in data:
        raise ProfileError(f"{path}: a model profile is one flat mapping; write the protocol's options at the "
                           f"top level, not under options")
    cap = data.get(ITEM_CAP_FIELD)
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap < math.inf):
        raise ProfileError(f"{path}: {ITEM_CAP_FIELD} must be a positive number of USD")
    fields = {key: value for key, value in data.items() if key not in ("name", ITEM_CAP_FIELD) and value is not None}
    try:
        registry.validate_profile(fields)
        session = registry.create_session(fields)
    except ValueError as exc:
        raise ProfileError(f"{path}: {exc}") from None
    if "api_key_env" in fields and getattr(session, "key_env", None) is None:
        raise ProfileError(f"{path}: the {protocol} protocol, as configured, sends no API key; remove api_key_env")
    reports_cost = session.info.usage_unit == "tokens_usd" and getattr(session, "prices", None) is not None
    if cap is not None and not reports_cost:
        raise ProfileError(f"{path}: {ITEM_CAP_FIELD} has no effect here: the {protocol} protocol, as configured, does "
                           f"not know its prices; remove the field")
    warnings = []
    if any(is_placeholder(value) for value in fields.values()):
        warnings.append("the profile still points at a placeholder host (*.example); replace it with your "
                        "server before running")
    return ModelProfile(path=path, name=name, fields=fields, warnings=tuple(warnings), reports_cost=reports_cost,
                        item_cost_cap_usd=None if cap is None else float(cap))


def credential(profile: ModelProfile, environ: Mapping[str, str] | None = None) -> tuple[str | None, bool, bool]:
    """``(variable, is set, named by the profile)`` for the profile's API key. ``variable`` is None when
    the protocol, as configured, sends no key. A variable the profile does not name is the protocol's default:
    whether the key is needed then depends on the protocol's options."""
    environ = os.environ if environ is None else environ
    name = getattr(profile.create_session(), "key_env", None)
    return name, bool(name and environ.get(name)), profile.api_key_env is not None and name is not None


def load_judge(value: str | None, run_dir: str | os.PathLike[str] | None = None) -> JudgeConfig:
    """The judge configuration for a ``--judge`` argument: ``off`` (or nothing), ``cache``, or the path of a
    judge profile. ``cache`` replays the stored answers of the judge that ``run_dir`` was last scored with."""
    if value in (None, "", "off"):
        return JudgeConfig(mode="off")
    if value == "cache":
        return JudgeConfig(mode="cache", **(read_judge_record(run_dir) if run_dir is not None else {}))
    path = Path(value)
    if value == "live" or not path.is_file():
        raise ProfileError(f"--judge takes off, cache or the path of a judge profile; {value!r} is none of them "
                           f"(a live judge needs a profile that names its endpoint and model)")
    data = read_mapping(path, "judge profile")
    _fields(data, JUDGE_FIELDS, path, "judge profile")
    mode = data.get("mode", "live")
    if mode not in JUDGE_FILE_MODES:
        raise ProfileError(f"{path}: mode must be live or cache")
    endpoint = _text(data, "endpoint", path, required=True)
    parts = urlsplit(endpoint)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        raise ProfileError(f"{path}: endpoint must be the http(s) root of an OpenAI-compatible API, for example "
                           f"https://api.openai.com/v1")
    timeout = data.get("timeout_s", 120.0)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ProfileError(f"{path}: timeout_s must be a positive number")
    omit = data.get("omit_request_fields") or []
    if not isinstance(omit, list) or not set(map(str, omit)) <= set(OPTIONAL_REQUEST_FIELDS):
        raise ProfileError(f"{path}: omit_request_fields is a list; it may name {', '.join(OPTIONAL_REQUEST_FIELDS)}")
    limit = data.get("token_limit_field", TOKEN_LIMIT_FIELDS[0])
    if limit not in TOKEN_LIMIT_FIELDS:
        raise ProfileError(f"{path}: token_limit_field must be {' or '.join(TOKEN_LIMIT_FIELDS)}")
    return JudgeConfig(mode=mode, model=_text(data, "model", path, required=True), base_url=endpoint.rstrip("/"),
                       api_key_env=_env_name(data, path) or DEFAULT_API_KEY_ENV, extra_headers=_headers(data, path),
                       expect_response_model=_text(data, "expect_response_model", path), timeout_s=float(timeout),
                       omit_request_fields=tuple(sorted(set(omit))), token_limit_field=limit)
