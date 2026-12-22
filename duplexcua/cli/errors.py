"""Errors that are the user's to fix: printed as one message, without a stack trace."""
from __future__ import annotations


class UserError(Exception):
    """Something the user can fix. ``hint`` says what to do next."""

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint

    def __str__(self) -> str:
        message = super().__str__()
        return f"{message}\n{self.hint}" if self.hint else message
