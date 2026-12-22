"""Checks of a judge before trials or scoring depend on it."""
from __future__ import annotations

import json
import os
import urllib.error

from duplexcua.runner.model_profile import is_placeholder
from duplexcua.scoring import judge as scoring_judge
from duplexcua.scoring.judge import DECODING, JudgeConfig, parse_response, redact_text

from .errors import UserError

PROBE_MESSAGES = [{"role": "system", "content": "This is a connection test. Answer with JSON only."},
                  {"role": "user", "content": 'Answer with exactly this JSON object: {"ok": true}'}]
MESSAGE_CHARS = 300
NO_JUDGE = ("No judge is configured. Items that need one stay open, and the report is then marked incomplete. The trials "
            "are not affected: score the run later with")


def _refusal(exc: urllib.error.HTTPError, key: str) -> str:
    """The start of an error answer, without the key and anything that looks like a credential."""
    try:
        text = exc.read(4000).decode("utf-8", "replace")
    except OSError:
        return ""
    try:
        error = json.loads(text)["error"]
        text = str(error["message"] if isinstance(error, dict) else error)
    except (ValueError, KeyError, TypeError):
        pass
    text = redact_text(text.replace(key, "") if key else text)
    return " ".join(text.split())[:MESSAGE_CHARS]


def probe(config: JudgeConfig) -> tuple[str, str] | None:
    """Ask the judge one harmless question with the settings of a real one. Returns None, or what is wrong and what
    to do. No benchmark content is sent."""
    body = config.adapt({"model": config.model, "messages": PROBE_MESSAGES, **DECODING})
    try:
        response = scoring_judge.post(config, body)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return (f"the judge refused the key in ${config.api_key_env} (HTTP {exc.code})",
                    f"Export a valid key: export {config.api_key_env}=...")
        if exc.code == 429:
            return "the judge answered with a rate limit or an exhausted quota (HTTP 429)", "Wait, or check the account"
        detail = _refusal(exc, os.environ.get(config.api_key_env, "").strip())
        settings = ", ".join(sorted(set(body) - {"model", "messages"}))
        return (f"the judge refused the request (HTTP {exc.code}){': ' + detail if detail else ''}",
                f"Check endpoint and model in the judge profile. The request also sets {settings}; when the server does "
                f"not accept one of them, see omit_request_fields and token_limit_field in docs/scoring.md")
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or type(exc).__name__
        return f"the judge at {config.base_url} cannot be reached ({reason})", "Check the endpoint in the judge profile"
    named = response.get("model") if isinstance(response, dict) else None
    if config.expect_response_model is not None and named != config.expect_response_model:
        return (f"the judge's answer names the model {named!r}, not {config.expect_response_model!r}",
                "Correct model or expect_response_model in the judge profile")
    _, error = parse_response(response, lambda answer: (answer, None))
    if error:
        return (f"the judge did not answer with a bare JSON object ({error})",
                "Choose a model or server that supports JSON answers")
    return None


def setup_problem(config: JudgeConfig) -> tuple[str, str] | None:
    """What is missing on this side, and what to do; None when a live judge can be asked, or none will be."""
    if config.mode != "live":
        return None
    if is_placeholder(config.base_url):
        return "the judge profile still points at a placeholder host", "Put your judge's address in the profile"
    if not os.environ.get(config.api_key_env, "").strip():
        return (f"the environment variable {config.api_key_env} is not set",
                f"The judge profile reads the API key from it: export {config.api_key_env}=... (any text for a server "
                f"without keys; to replay stored answers only, use --judge cache)")
    return None


def require(config: JudgeConfig, contact: bool = True) -> None:
    """Raise :class:`UserError` unless the judge is ready."""
    found = setup_problem(config)
    if found:
        raise UserError(*found)
    if config.mode == "live" and contact:
        found = probe(config)
        if found:
            raise UserError(found[0], f"{found[1]}.\nCheck again with: duplexcua doctor --judge JUDGE.yaml (or skip the "
                                      f"test request with --no-probe)")
