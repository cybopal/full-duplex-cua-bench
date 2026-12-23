"""``duplexcua tasks``: list the items of the local dataset and show one item's card."""
from __future__ import annotations

import json
from typing import Any, Mapping

from duplexcua.runner.plan import PlanError, select_items as select, subsets
from duplexcua.tasks import Dataset


def select_items(dataset, suite, language, spec, *, plans=None):
    if suite != "macos" or spec.strip() != "supported":
        return select(dataset, suite, language, spec)
    from duplexcua.envs.macos.plans import load_plans
    from duplexcua.envs.macos.suite import setup_problem

    plans = load_plans(dataset.root) if plans is None else plans
    base_tasks = dataset.base_tasks(suite)
    ids = [i for i, c in dataset.cards(suite, language).items() if not setup_problem(c, plans, base_tasks)]
    if not ids:
        raise PlanError("no macOS items have a supported setup in this dataset")
    return ids


def rows(dataset: Dataset, suite: str, language: str, spec: str = "all") -> list[dict[str, str]]:
    """``item_id``, ``type``, ``app`` and ``task_id`` of the selected items."""
    cards = dataset.cards(suite, language)
    return [{"item_id": i, "type": cards[i].type, "app": cards[i].app, "task_id": cards[i]["task_id"]}
            for i in select_items(dataset, suite, language, spec)]


def format_rows(items: list[dict[str, str]], named: Mapping[str, list[str]]) -> str:
    width = max((len(r["item_id"]) for r in items), default=7)
    lines = [f"{'item id':<{width}}  {'type':<12}  app"] + [
        f"{r['item_id']:<{width}}  {r['type']:<12}  {r['app']}" for r in items]
    lines.append(f"\n{len(items)} item(s).")
    if named:
        lines.append("Subsets of this dataset: " + ", ".join(f"{name} ({len(ids)})" for name, ids in sorted(named.items())))
    return "\n".join(lines)


def show(dataset: Dataset, suite: str, language: str, item_id: str) -> dict[str, Any]:
    """One item card, as stored in the local dataset."""
    return dict(dataset.card(suite, language, item_id))


def format_card(card: Mapping[str, Any]) -> str:
    return json.dumps(card, indent=2, ensure_ascii=False)


__all__ = ["rows", "format_rows", "show", "format_card", "subsets"]
