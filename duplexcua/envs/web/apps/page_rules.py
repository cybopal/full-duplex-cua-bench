"""Page conditions of an application, read from the dataset.

Page conditions quote content of the seeded world (titles, names, message texts), so they are data:
``env/web/apps/<app>.json`` holds ``{"dom_predicates": {name: rule}}``. A rule is a rule of
:mod:`duplexcua.envs.web.dom_state` whose optional ``url`` part is a specification instead of a function:

``"<name>"``
    the URL condition of that name in the application's ``PREDICATES``;
``{"where": "<condition>", "args": [...]}``
    a parametrised URL condition of the application module, called with the arguments;
``{"any_of": [specification, ...]}``
    true when one of the specifications is.
"""
from __future__ import annotations

from typing import Any, Callable, Iterator, Mapping

from duplexcua.envs.web.data import app_data

UrlPredicate = Callable[[str], bool]


def url_predicate(spec: Any, predicates: Mapping[str, UrlPredicate],
                  conditions: Mapping[str, Callable[..., UrlPredicate]]) -> UrlPredicate:
    """The URL condition a specification stands for."""
    if isinstance(spec, str):
        return predicates[spec]
    if "any_of" in spec:
        parts = [url_predicate(part, predicates, conditions) for part in spec["any_of"]]
        return lambda url: any(part(url) for part in parts)
    return conditions[spec["where"]](*spec.get("args", ()))


class PageRules(Mapping[str, dict]):
    """``{name: rule}`` of one application, built from the dataset when first used.

    ``predicates`` are the application's named URL conditions and ``conditions`` its parametrised ones.
    ``expand`` rewrites every selector (to fill in identifiers that differ between image builds).
    """

    def __init__(self, app: str, predicates: Mapping[str, UrlPredicate],
                 conditions: Mapping[str, Callable[..., UrlPredicate]] | None = None,
                 expand: Callable[[str], str] | None = None):
        self._app = app
        self._predicates = predicates
        self._conditions = conditions or {}
        self._expand = expand
        self._built: dict[str, dict] | None = None

    def _rules(self) -> dict[str, dict]:
        if self._built is None:
            self._built = {name: self._build(rule)
                           for name, rule in app_data(self._app)["dom_predicates"].items()}
        return self._built

    def _build(self, rule: Mapping[str, Any]) -> dict:
        out = {key: value for key, value in rule.items() if key not in ("url", "any")}
        if "url" in rule:
            out["url"] = url_predicate(rule["url"], self._predicates, self._conditions)
        out["any"] = [{**alternative, "selector": self._expand(alternative["selector"])} if self._expand
                      else dict(alternative) for alternative in rule["any"]]
        return out

    def __getitem__(self, name: str) -> dict:
        return self._rules()[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._rules())

    def __len__(self) -> int:
        return len(self._rules())
