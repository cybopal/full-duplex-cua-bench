"""Removal of credentials and local paths from evidence before it is put into a judge request."""
from __future__ import annotations

import re
from typing import Any

REDACTED = "[redacted]"
TRUNCATED = "[truncated]"
ELLIPSIS = "\u2026"
MAX_DEPTH, MAX_KEYS, MAX_ITEMS, MAX_TEXT = 5, 50, 30, 1000

SECRET_NAME = re.compile(r'(password|passphrase|secret|token|authorization|\bauth\b|cookie|'
                         r'(?:api|private|access)[_ -]?key)', re.I)
# Whole paths are consumed first (dots included) and then inspected component by component.
_CREDENTIAL = re.compile(
    r'(?i)(?P<path>(?<![A-Za-z0-9_+/=.\-])'
    r'(?:/Users/|/tmp/|/Applications/|/private/)[^\s\"\'<>*]*)|'
    r'(?:(?:' + SECRET_NAME.pattern + r')[ \t]*[:=][ \t]*|\b[A-Za-z_][A-Za-z0-9_-]*=)'
    r'(?:Bearer[ \t]+)?(?:\"[^\"\r\n]*\"|\'[^\'\r\n]*\'|[^\s\"\'<>*]+)|'
    r'(?:sk-|Bearer\s+|gh[pousr]_|github_pat_|AKIA)[A-Za-z0-9_+/=-]+|'
    r'(?:' + SECRET_NAME.pattern + r')(?:[ \t]+[^\s\"\'<>*]+)?|'
    r'(?=[A-Za-z0-9_+/=-]*[A-Za-z])'
    r'(?=[A-Za-z0-9_+/=-]*[0-9])[A-Za-z0-9_+/=-]{32,}')
_PRIVATE_KEY = re.compile(r'-----BEGIN[^\r\n]*PRIVATE KEY-----.*?'
                          r'(?:-----END[^\r\n]*PRIVATE KEY-----|\Z)', re.S)


def redact_text(text: str) -> str:
    """The text with key material, credential assignments and opaque tokens replaced.

    A local path is kept, but everything after a component named like a secret is removed and
    every component is redacted on its own.
    """
    def replace(match: re.Match[str]) -> str:
        if match.lastgroup != "path":
            return REDACTED
        parts = match.group().split("/")
        for index, part in enumerate(parts):
            if SECRET_NAME.fullmatch(part):
                parts[index:] = [REDACTED]
                break
        return "/".join(redact_text(part) for part in parts)

    return _CREDENTIAL.sub(replace, _PRIVATE_KEY.sub(REDACTED, text))


def redact_strings(value: Any) -> Any:
    """Copy of a JSON value with every string redacted and every value under a secret-like key removed."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {key: REDACTED if SECRET_NAME.search(key) else redact_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_strings(item) for item in value]
    return value


def bounded_redaction(value: Any, depth: int = 0) -> Any:
    """Redacted copy of a logged value, cut to a bounded size: nesting, number of entries, text length."""
    if depth > MAX_DEPTH:
        return TRUNCATED
    if isinstance(value, dict):
        return {str(key): REDACTED if SECRET_NAME.search(str(key)) else bounded_redaction(item, depth + 1)
                for key, item in list(value.items())[:MAX_KEYS]}
    if isinstance(value, list):
        return [bounded_redaction(item, depth + 1) for item in value[:MAX_ITEMS]]
    if isinstance(value, str):
        value = redact_text(value)
        return value[:MAX_TEXT] + (ELLIPSIS if len(value) > MAX_TEXT else "")
    return value if value is None or type(value) in (bool, int, float) else str(type(value))
