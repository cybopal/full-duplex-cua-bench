"""Rows read from an application's own database, keyed by the id each of them must have."""
from __future__ import annotations

from typing import Any


def keyed(rows: Any) -> dict[str, dict[str, Any]]:
    """``{id: row}``; raises unless ``rows`` is a list of mappings whose ids are distinct, non-empty strings."""
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("the rows are not a list of records")
    by_id = {row["id"]: row for row in rows}
    if len(by_id) != len(rows) or not all(isinstance(ident, str) and ident for ident in by_id):
        raise ValueError("the rows do not have distinct ids")
    return by_id
