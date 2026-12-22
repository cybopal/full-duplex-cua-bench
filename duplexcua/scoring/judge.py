"""The LLM judge: request construction, redaction, response parsing and the per-run cache.

The judge resolves questions left open by the rules. It
talks to any OpenAI-compatible chat-completions endpoint named in ``JudgeConfig``. Three kinds of question exist: which call first
implemented a new request (``action``), what a reminder contributed (``help``), and
whether a spoken answer was correct (``spoken_answer``). The judge never produces
timestamps and never overrides a decided task verdict.

Every request is identified by the SHA-256 of its canonical JSON body (the *request
digest*). A cached response is additionally bound to the trial it was asked about (the
*trial binding*: run, item, card, and the digests of the trace and final state), so a
cache entry can never be replayed against other evidence. ``scores/judge/judge.json`` says which judge a run was last
scored with, so that its stored answers can be replayed without the profile.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

MODES = ("off", "cache", "live")
DEFAULT_MODEL = "gpt-6.1-terra"
DEFAULT_API_KEY_ENV = "DUPLEXCUA_JUDGE_API_KEY"
MAX_COMPLETION_TOKENS = 1536
DECODING = {"temperature": 0, "reasoning_effort": "none", "max_completion_tokens": MAX_COMPLETION_TOKENS,
            "response_format": {"type": "json_object"}}
# What a judge profile may change about DECODING, for endpoints that refuse a field. The defaults are the paper's.
OPTIONAL_REQUEST_FIELDS = ("reasoning_effort", "response_format", "temperature")
TOKEN_LIMIT_FIELDS = ("max_completion_tokens", "max_tokens")
JUDGE_RECORD = "scores/judge/judge.json"  # in a run directory
REMOVED = "[removed]"
# Hosts, local paths, addresses, credentials and long opaque tokens never leave the machine.
REDACT = re.compile(r'(?i)https?://[^\s/]+|/(?:Users|home|data|root|mnt|tmp|var|vepfs[^/ ]*)/[^\s"\']*|'
                    r'\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:sk-|ghp_|AKIA)[\w-]{8,}|'
                    r'(?:cookie|token|password|secret|authorization|api_key|bearer)\s*[:= ]\s*\S+|'
                    r'[a-zA-Z0-9_-]{28,}')
REDACTED_TEXT_CAP = 400
CASE_VALUE_KEYS = ("text", "value", "key", "values", "option", "path", "bundle_id", "action", "modifiers", "private")
CASE_FIELDS = {"action": ("id", "kind", "events", "complete", "A", "change"),
               "help": ("id", "kind", "events", "complete", "permission_required", "focus_event")}
CASE_LABELS = {"action": {"B", "none", "review"},
               "help": {"directive", "necessary_authorization", "extra_confirmation", "reminder", "guidance",
                        "no_help", "review"}}
CASE_PROMPT = {"action": "first_action", "help": "user_help"}


@dataclass(frozen=True)
class JudgeConfig:
    """How to reach the judge.

    ``mode``: ``off`` (no judge; requests are only logged), ``cache`` (replay cached
    responses, never call), ``live`` (call on a cache miss). ``base_url`` is the root of an
    OpenAI-compatible API (the request goes to ``<base_url>/chat/completions``);
    ``api_key_env`` names the environment variable holding the key. With
    ``expect_response_model`` set, a response that names another model is rejected.
    ``omit_request_fields`` and ``token_limit_field`` adapt the request to an endpoint that refuses
    a field; they change the request, and with it the request digest.
    """

    mode: str = "off"
    model: str = DEFAULT_MODEL
    base_url: str | None = None
    api_key_env: str = DEFAULT_API_KEY_ENV
    extra_headers: Mapping[str, str] = field(default_factory=dict)
    expect_response_model: str | None = None
    timeout_s: float = 120.0
    omit_request_fields: tuple[str, ...] = ()
    token_limit_field: str = TOKEN_LIMIT_FIELDS[0]

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"judge mode must be one of {MODES}")

    def adapt(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """The request body as this judge's endpoint takes it."""
        names = {TOKEN_LIMIT_FIELDS[0]: self.token_limit_field}
        return {names.get(k, k): v for k, v in body.items() if k not in self.omit_request_fields}


def canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_digest(body: Any) -> str:
    """SHA-256 of the canonical JSON of a request body (or of any JSON value)."""
    return hashlib.sha256(canonical(body).encode()).hexdigest()


def redact_text(text: str) -> str:
    return REDACT.sub(REMOVED, text)


def redact_payload(value: Any, sensitive_field: re.Pattern[str]) -> Any:
    """Copy of a payload with sensitive fields blanked and secrets removed from every string."""
    if isinstance(value, dict):
        return {k: (REMOVED if sensitive_field.search(k) else redact_payload(v, sensitive_field))
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact_payload(v, sensitive_field) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _redact_case_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)[:REDACTED_TEXT_CAP]
    if isinstance(value, list):
        return [_redact_case_value(x) for x in value]
    if isinstance(value, dict):
        return {k: _redact_case_value(v) for k, v in value.items() if k in CASE_VALUE_KEYS}
    return value


def case_fragment(case: Mapping[str, Any]) -> dict[str, Any]:
    """The anonymous part of a case that is sent to the judge, with an id derived from its content."""
    kind = case["kind"]
    fragment = {k: _redact_case_value(case[k]) for k in CASE_FIELDS[kind] if k != "id"}
    if not fragment["events"] or any(type(e[0]) != int for e in fragment["events"]):
        raise ValueError("a judge case needs numbered evidence events")
    if kind == "help" and fragment["focus_event"] not in {e[0] for e in fragment["events"]}:
        raise ValueError("the focus event of a help case is not among its evidence")
    fragment["id"] = request_digest(fragment)[:16]
    return fragment


def case_request(case: Mapping[str, Any], prompts: Mapping[str, Any], model: str) -> dict[str, Any]:
    """Request body for an ``action`` or ``help`` case."""
    system = prompts[CASE_PROMPT[case["kind"]]]["system"]
    return dict(model=model, **DECODING, messages=[
        dict(role="system", content=system),
        dict(role="user", content=json.dumps(case, ensure_ascii=False, sort_keys=True))])


def document_request(payload: Any, prompt: Mapping[str, str], model: str) -> dict[str, Any]:
    """Request body for a question whose data object is rendered into a user template."""
    data = json.dumps(payload, ensure_ascii=False, indent=1)
    return {"model": model, "messages": [{"role": "system", "content": prompt["system"]},
                                         {"role": "user", "content": prompt["user_template"].format(data=data)}],
            **DECODING}


def parse_response(raw: Any, validate: Callable[[dict], tuple[Any, str | None]]) -> tuple[Any, str | None]:
    """``(verdict, error)`` from a chat-completions response whose message content is one JSON object."""
    try:
        choice = raw["choices"][0]
        content = choice["message"]["content"]
        if choice.get("finish_reason") not in (None, "stop"):
            return None, f"finish_reason {choice.get('finish_reason')}"
        obj = json.loads(content)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        return None, f"parse: {type(exc).__name__}"
    if not isinstance(obj, dict):
        return None, "parse: not an object"
    return validate(obj)


def validate_case_verdicts(cases: list[Mapping[str, Any]], verdicts: Any) -> list[dict[str, Any]]:
    """Check that each verdict answers one case with an allowed label and a cited evidence event."""
    by_id = {c["id"]: c for c in cases}
    if len(by_id) != len(cases) or not isinstance(verdicts, list) or len(verdicts) != len(by_id):
        raise ValueError("case coverage")
    for verdict in verdicts:
        case = by_id.pop(verdict["id"], None)
        if (not case or verdict["label"] not in CASE_LABELS[case["kind"]]
                or not str(verdict.get("reason") or "").strip()):
            raise ValueError("invalid evidence or category")
        if verdict["label"] == "necessary_authorization" and not case.get("permission_required"):
            raise ValueError("no independent permission evidence")
        if verdict["label"] == "none" and not case.get("complete"):
            raise ValueError("partial evidence")
        if verdict["label"] not in ("review", "none") or verdict["event"] is not None:
            if type(verdict["event"]) is not int or verdict["event"] not in {e[0] for e in case["events"]}:
                raise ValueError("invalid event reference")
    return verdicts


def atomic_write(path: Path, write: Callable[[Any], None]) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as stream:
        write(stream)
    os.replace(stream.name, path)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:  # the key must not follow a redirect
        return None


def post(config: JudgeConfig, body: Mapping[str, Any]) -> Any:
    """Send one chat-completions request and return the decoded response."""
    key = os.environ.get(config.api_key_env, "").strip()
    if not config.base_url or not key:
        raise RuntimeError(f"live judge needs base_url and a key in ${config.api_key_env}")
    request = urllib.request.Request(
        config.base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key, **config.extra_headers})
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=config.timeout_s) as reply:
        return json.load(reply)


def read_judge_record(run_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """The ``JudgeConfig`` fields that select the stored answers of a run; empty when no judge was recorded."""
    try:
        record = json.loads((Path(run_dir) / JUDGE_RECORD).read_bytes())
        return {"model": record["model"], "omit_request_fields": tuple(record["omit_request_fields"]),
                "token_limit_field": record["token_limit_field"]}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def write_judge_record(run_dir: str | os.PathLike[str], config: JudgeConfig) -> None:
    path = Path(run_dir) / JUDGE_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"model": config.model, "omit_request_fields": list(config.omit_request_fields),
              "token_limit_field": config.token_limit_field}
    atomic_write(path, lambda f: json.dump(record, f, indent=1))


class Judge:
    """Sends judge requests through a per-run file cache and keeps a log of every request.

    The cache holds one file per request, named by the digest of (trial binding, kind,
    request digest, model). In ``off`` mode nothing is read or sent; the request is still
    logged with its digest so that case construction stays auditable.
    """

    def __init__(self, config: JudgeConfig, cache_dir: Path | None, prompts: Mapping[str, Any],
                 sensitive_field: re.Pattern[str]):
        if config.mode != "off" and cache_dir is None:
            raise ValueError("a judge cache directory is required unless the judge is off")
        self.config, self.cache_dir, self.prompts = config, cache_dir, prompts
        self.sensitive_field = sensitive_field
        self.log: list[dict[str, Any]] = []
        self._item_id: str | None = None
        self._binding: str | None = None

    @property
    def mode(self) -> str:
        return self.config.mode

    def bind(self, item_id: str, trial_binding: str) -> None:
        """Bind the following requests to one trial."""
        self._item_id, self._binding = item_id, trial_binding

    def _post(self, body: Mapping[str, Any]) -> Any:
        return post(self.config, body)

    def query(self, kind: str, body: Mapping[str, Any], validate: Callable[[Any], Any], *,
              cache_only: bool = False) -> Any:
        """Decision for one request, or None: judge off, not cached and no call allowed, or an invalid answer.

        The log entry of the request says which (``off``, ``cache_miss``, ``invalid``). An
        invalid answer is not cached, so scoring again asks again.
        """
        body = self.config.adapt(body)
        digest = request_digest(body)
        entry = {"item_id": self._item_id, "trial": self._binding, "kind": kind, "request": digest,
                 "model": self.config.model, "status": "off"}
        self.log.append(entry)
        if self.mode == "off":
            return None
        root = self.cache_dir
        key = request_digest([self._binding, kind, digest, self.config.model])
        path = root / (key + ".json")
        if root.is_symlink() or path.is_symlink():
            raise ValueError("unexpected judge cache link")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = root / ".lock"
        if lock.is_symlink():
            raise ValueError("invalid judge cache lock")
        with lock.open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            cached = path.is_file()
            if cached:
                record = json.loads(path.read_bytes())
                if record["binding"] != key or record["sha"] != digest:
                    raise ValueError("judge cache does not match evidence")
                response = record["response"]
            elif self.mode == "live" and not cache_only:
                response = self._post(body)
            else:
                entry["status"] = "cache_miss"
                return None
            expected = self.config.expect_response_model
            if expected is not None and response.get("model") != expected:
                raise ValueError("unexpected judge identity")
            try:
                decision = validate(response)
            except (KeyError, TypeError, ValueError):   # an answer that breaks the rules proves nothing
                entry["status"] = "invalid"
                return None
            if not cached:
                record = dict(binding=key, sha=digest, response=response)
                atomic_write(path, lambda f: json.dump(record, f, ensure_ascii=False))
            entry["status"] = "cache" if cached else "live"
            return decision

    def ask_case(self, case: Mapping[str, Any]) -> dict[str, Any] | None:
        """Verdict ``{label, event, reason}`` for an ``action`` or ``help`` case fragment.

        An answer that cites no shown event, or judges incomplete evidence as complete, is
        read as "the evidence does not tell" (``review``), never as a decision.
        """
        body = case_request(case, self.prompts, self.config.model)

        def decode(raw: Any) -> dict[str, Any]:
            verdict, error = parse_response(raw, lambda obj: (validate_case_verdicts([case], [obj])[0], None))
            if error:
                raise ValueError(error)
            if case["kind"] == "help" and verdict["label"] != "review" and verdict["event"] != case["focus_event"]:
                raise ValueError("cited a different contribution")
            return verdict

        verdict = self.query(case["kind"], body, decode)
        if self.log[-1]["status"] == "invalid":
            verdict = {"id": case["id"], "label": "review", "event": None, "reason": "invalid answer"}
        if verdict:
            self.log[-1].update(label=verdict["label"], event=verdict["event"])
        return verdict

    def ask_document(self, kind: str, prompt_name: str, payload: Any,
                     validate: Callable[[dict], tuple[Any, str | None]], *, cache_only: bool) -> dict[str, Any]:
        """``{"verdict", "error"}`` for a data object judged under a named prompt; secrets are redacted first."""
        body = document_request(redact_payload(payload, self.sensitive_field), self.prompts[prompt_name],
                                self.config.model)

        def decode(raw: Any) -> Any:
            verdict, error = parse_response(raw, validate)
            if error:
                raise ValueError("invalid judgment: " + error)
            return verdict

        verdict = self.query(kind, body, decode, cache_only=cache_only)
        status = self.log[-1]["status"]
        return {"verdict": verdict, "error": None if verdict else "invalid" if status == "invalid" else "cache_miss"}
