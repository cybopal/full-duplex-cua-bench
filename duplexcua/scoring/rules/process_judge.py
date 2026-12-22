"""Sending a review request about the agent's speech to the judge.

A request is a JSON data object (the question, what the agent said, the evidence). It is
redacted, rendered under a fixed system prompt and identified by the digest of the rendered
request, so the same evidence always asks the same question.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

from ..judge import Judge, document_request, parse_response, redact_payload
from .process_redaction import redact_strings


def ask_judge(judge: Judge, kind: str, system: str, user_prefix: str, request: Mapping[str, Any],
              validate: Callable[[Mapping[str, Any], Any], Any]) -> dict[str, Any] | None:
    """The judge's verdict on a request, or None when the judge is off or has no cached answer.

    ``validate(request, verdict)`` must raise ValueError for a verdict that does not fit the
    request; such a reply, like one that is not a JSON object, raises ValueError here.
    """
    prompt = {"system": system, "user_template": user_prefix.replace("{", "{{").replace("}", "}}") + "{data}"}
    body = document_request(redact_payload(redact_strings(request), judge.sensitive_field), prompt,
                            judge.config.model)

    def decode(raw: Any) -> dict[str, Any]:
        verdict, error = parse_response(raw, lambda obj: (obj, None))
        if error:
            raise ValueError("invalid judgment: " + error)
        validate(request, verdict)
        return verdict

    return judge.query(kind, body, decode)
