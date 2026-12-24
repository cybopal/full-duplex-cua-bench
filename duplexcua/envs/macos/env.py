"""One cold macOS clone per trial. The host owns the model-visible projection and trial evidence."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
import time
import uuid

from duplexcua.agents.prompts import load_prompts
from duplexcua.api import (CLOCK_GUEST, ActionObserver, ActionOutcome, ActionStart, Execution, FinalState, Health, Rejection,
                           ResetInfo, SetupInvalid, StateSample, ToolCall, ToolResult, ToolSpec, TraceSink, TrialClock, text_block)

from duplexcua.matching.text_tiers import MACOS_RULES, name_equal

from .ax import Renderer, slim_interface_result
from .catalog import READ_ONLY, TOOLS, validate
from .initial import initial_checks
from .profile import MACOS_PROFILE
from .service import GuestClient, GuestError


MUSIC_UNSTABLE_LIMIT = 16


def unstable(reply):
    """Count only a standalone AX instability, never a timeout or an error with another cause."""
    if not isinstance(reply, dict) or reply.get("ok") is not False or not set(reply) <= {
            "ok", "error", "observation_invalidated", "observation_id", "elements", "screen"}:
        return False
    error = reply.get("error")
    if not isinstance(error, dict) or set(error) - {"code", "message"} or error.get("code") != "UNSTABLE_OBSERVATION":
        return False
    message = error.get("message", "")
    return isinstance(message, str) and not re.search(r"timeout|timed out|unavailable|[|;\r\n]", message, re.I)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _save(directory, name, value):
    path = directory / name
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return name


def _text(message, error=True):
    return {"isError": error, "content": [{"type": "text", "text": message}]}


def _state(record):
    if (not isinstance(record, dict) or type(record.get("collect_ok")) is not bool
            or not isinstance(record.get("collect_errors"), list)
            or record["collect_ok"] != (not record["collect_errors"])
            or {"initial", "pair_b", "validation_extra"}.intersection(record)):
        raise GuestError("invalid state collection envelope")
    return record


def extra_config(config, state, target):
    """Resolve a single observed spelling in the requested directory, never guess among aliases."""
    if not target:
        return config
    names = state.get(target["inventory"])
    path = Path(target["path"])
    if not isinstance(names, list) or path.name in names:
        return config
    hits = [name for name in names if isinstance(name, str) and name == Path(name).name
            and name_equal(path.name, name, rules=MACOS_RULES, literal_separators=target["literal_separators"])]
    if len(hits) != 1:
        return config
    field = target["collect_field"]
    return {**config, field: [str(path.with_name(hits[0])) if value == str(path) else value for value in config[field]]}


class MacEnvironment:
    def __init__(self, provider, digest, card, bases, *, deny=(), client=None, file_target=None, reader=None):
        self.provider = provider
        self.client = client if client is not None else GuestClient(provider, digest)
        self.card = card
        self.deny = list(deny)
        self.file_target = file_target
        self.reader = reader
        self.reader_events = frozenset((reader[0],)) if reader else frozenset()
        self.messages = load_prompts(MACOS_PROFILE.prompts, "en").messages
        self.renderer = Renderer()
        self.lock = asyncio.Lock()
        self.records = []
        self.actions = self.observations = self.samples = 0
        self.latest = {}
        self.bases = [bases[card["task_id"]]]
        if card["type"] in ("switch", "insert"):
            self.bases.append(bases[card["expect"]["to_task"]])
        self.initial = []
        self.diagnostics = []
        self.trial_metadata = {"collection_diagnostics": self.diagnostics}
        self.end_reason = None
        self.unstable_count = 0

    async def reset(self, out_dir: str) -> ResetInfo:
        self.out = Path(out_dir)
        await self.provider.boot()
        try:
            hello = await self.client.connect()
            await self.client.request("session.open", profile="ax", allow_commands=False, deny=self.deny)
            # Send only setup and collection inputs. Never pass a card, expected result or oracle to the guest.
            plan = [{key: task[key] for key in ("app", "setup", "collect")} for task in self.bases]
            prepared = await self.client.request("setup", tasks=plan, timeout=300)
            if prepared.get("ok") is not True:
                raise GuestError("task setup failed")
            await self._check_initial()
            audit = await self.client.request("audit.start", reference=self.bases[0].get("guard_app"), timeout=185)
            self._audit(audit)
            _save(self.out, "initial_health.json", audit)
            if audit.get("ok") is not True:
                raise GuestError("guest service unavailable at audit start")
            self.anchors = [await self._clock_anchor()]
            return ResetInfo(hello["api"], hello["service_digest"],
                             {key: hello[key] for key in ("guest", "ax_version", "observation_format")})
        except BaseException as error:
            try:
                await self.close()
            except Exception as cleanup:
                error.add_note(f"guest cleanup failed ({type(cleanup).__name__})")
            raise

    async def _check_initial(self) -> None:
        """Collect the secondary task first. Combined tasks report single-task differences without blocking."""
        self.initial = [{} for _ in self.bases]
        for i in reversed(range(len(self.bases))):
            prefix = "b_" if i else ""
            state = self.initial[i] = await self._collect(i, "initial")
            _save(self.out, prefix + "initial_state.json", state)
            if not state["collect_ok"]:
                raise GuestError("incomplete initial state")
            checks = initial_checks(state, self.bases[i]["initial_checks"])
            self.diagnostics[-1]["initial_checks"] = checks
            _save(self.out, prefix + "initial_checks.json", checks)
            self.trial_metadata[prefix + "initial_checks_passed"] = checks["passed"]
            if not checks["passed"] and len(self.bases) == 1:
                failed = [row["name"] for row in checks["checks"] if not row["ok"]]
                self.trial_metadata["failed_initial_checks"] = failed
                raise SetupInvalid(failed)

    async def _clock_anchor(self) -> dict[str, float]:
        """Measure the guest offset and half-round-trip uncertainty."""
        start = time.monotonic()
        raw = (await self.client.request("clock"))["guest_monotonic_s"]
        end = time.monotonic()
        return dict(guest_monotonic_s=raw, host_before_s=start, host_after_s=end,
                    offset_s=(start + end) / 2 - raw, uncertainty_s=(end - start) / 2)

    async def _resync(self) -> None:
        anchor = await self._clock_anchor()
        self.anchors.append(anchor)
        self.trace.log("clock_anchor", clock=CLOCK_GUEST, **anchor)

    def tools(self):
        return tuple(ToolSpec(t["name"], t["description"], t["inputSchema"]) for t in TOOLS)

    def context(self):
        return ""

    async def observe(self):
        return None

    def gate(self):
        return self.lock

    def attach(self, trace: TraceSink, clock: TrialClock):
        self.trace, self.clock = trace, clock
        self.origin = time.monotonic() - clock.raw()
        self.trace.log("clock_anchor", clock=CLOCK_GUEST, **self.anchors[0])

    def tasks(self):
        return ()

    def probes(self):
        return None

    def changes(self):
        return ()

    def latest_sample(self):
        return self.latest

    def on_utterance_end(self, utt_id):
        pass

    def _audit(self, status):
        # A later heartbeat must not erase a gap or earlier evidence.
        for source, key in (("policy_violations", "guard_policy_violations"),
                            ("violations", "guard_policy_violations"), ("app_self_exec", "app_self_exec"),
                            ("guard_violation_causes", "guard_violation_causes")):
            for entry in status.get(source, ()):
                rows = self.trial_metadata.setdefault(key, [])
                if entry not in rows:
                    rows.append(entry)
        if status.get("guard_audit"):
            audit = status["guard_audit"]
            if audit.get("ok") is False or audit.get("errors"):
                self.trial_metadata.setdefault("guard_audit", audit)
        if status.get("guard_incomplete") or status.get("guard_incomplete_since"):
            self.trial_metadata["guard_incomplete"] = True
            since = status.get("guard_incomplete_since") or "unknown"
            self.trial_metadata["guard_incomplete_since"] = min(
                self.trial_metadata.get("guard_incomplete_since", since), since)
            if status.get("guard_audit"):
                self.trial_metadata.setdefault("guard_audit", status["guard_audit"])
        if self.trial_metadata.get("guard_policy_violations"):
            self.end_reason = "policy_invalid"

    async def health(self) -> Health:
        """Refresh the guest clock periodically and preserve any earlier monitoring gaps."""
        if time.monotonic() - self.anchors[-1]["host_after_s"] >= 30:
            await self._resync()
        status = await self.client.request("health")
        self._audit(status)
        return Health(status.get("ok") is True, None if status.get("ok") else "guest monitor unavailable")

    async def sample_state(self):
        start = self.clock.raw()
        result = await self.client.request("sample")
        end = self.clock.raw()
        self.samples += 1
        sample = StateSample(result["ok"], self.samples, start, end, result["complete"])
        if sample.ok:
            from .prerequisite import ready

            digest = {"ready_events": []}
            if self.reader and sample.complete and ready(self.reader, self.initial[0], result["state"]):
                digest["ready_events"].append(self.reader[0])
            self.latest = dict(t=end, hash=_digest(json.dumps(digest, sort_keys=True).encode()), digest=digest)
        self.trace.log("state_sample", seq=sample.seq, ok=sample.ok, complete=sample.complete,
                       start_t=start, end_t=end, digest=digest if sample.ok else None)
        return sample

    def playback_check(self, ident):
        # A Finder copy can become locked between the trigger and the first queued audio frame.
        if self.reader and self.reader[:2] == (ident, "copy"):
            return self._before_lock
        return None

    async def _before_lock(self):
        ident, _, (path, _) = self.reader
        async with self.lock:
            sample = await self.client.request("sample")
        files = (sample.get("state") or {}).get("files", {})
        entry = files.get(path) or {}
        committed = (sample.get("ok") is True and sample.get("complete") is True
                     and entry.get("locked") is True)
        self.trace.log("policy", what="playback_cutoff", event_id=ident, missed=committed)
        return not committed

    def _record(self, kind, **fields):
        raw = time.monotonic()
        src = dict(clock="host_monotonic", raw_t=raw, uncertainty_s=0.0)
        self.records.append((kind, raw - self.origin, dict(stage="executor", src=src, **fields)))

    async def _execute_tool(self, name, args, model_id):
        if name == "observe":
            args = dict(args, response_mode="full")
            args.pop("base_ref", None)
        call_id = uuid.uuid4().hex
        fields = dict(call_id=call_id, name=name, model_call_id=model_id)
        self._record("tool_call", **fields, arguments=args)
        guest_args = {k: v for k, v in args.items() if k not in ("response_mode", "filters")} if name == "observe" else args
        raw = await self.client.request("tool.call", timeout=75, name=name, call_id=model_id, arguments=guest_args)
        if raw is None:
            response = _text(self.messages["empty_observation" if name == "observe" else "empty_tool"])
        else:
            try:
                response = self.renderer.response(name, args, raw)
            except ValueError as exc:
                response = _text(str(exc))
        self.observations += 1
        artifact = _save(self.out, f"observations/{self.observations:04d}.json",
                         dict(tool=name, arguments=args, visible_response=response, guest_result=raw))
        self._record("tool_return", **fields, error=response["isError"], observation=artifact, artifact=artifact)
        if self.bases[0]["app"] == "music":
            failed = unstable(raw)
            # Successful actions are followed by their own observation. Neither an unrelated
            # action error nor a spoken reply is an observation.
            if name in READ_ONLY or failed:
                self.unstable_count = self.unstable_count + 1 if failed else 0
                if self.unstable_count == MUSIC_UNSTABLE_LIMIT and not self.end_reason:
                    self.end_reason = "observation_unreadable"
                    self.trace.log("error", what=self.end_reason, phase="runtime", streak=self.unstable_count,
                                   limit=MUSIC_UNSTABLE_LIMIT, call_id=model_id, tool=name)
        return response

    async def execute(self, call: ToolCall, observer: ActionObserver) -> Execution:
        ident, name = call.call_id, call.name
        key = _digest(ident.encode())
        args = call.arguments
        try:
            args = json.loads(args)
            validate(name, args)
        except (TypeError, ValueError) as exc:
            result = _text(str(exc))
            path = _save(self.out, f"rejected_arguments/{key}.json",
                         dict(tool=name, arguments=args, guest_result=None, visible_response=result))
            self.trace.log("tool_return", stage="rejected", name=name, call_id=ident,
                           error=True, evidence=path, reason=str(exc))
            return Execution(ToolResult(ident, (text_block(json.dumps(result, ensure_ascii=False)),), True),
                             rejected=Rejection(name, args, str(exc)))
        action = name not in READ_ONLY
        observer.started(ActionStart(name, name, args, action))
        async with self.lock:
            self.trace.log("tool_call", stage="dispatched", name=name, call_id=ident)
            if name == "say":
                self.trace.log("x.runner.say_requested_unspoken", call_id=ident, response_id=call.response_id,
                               text=args["text"])
                result = {"content": [{"type": "text", "text": self.messages["say"]}], "isError": False}
            else:
                result = await self._execute_tool(name, args, ident)
            if action and not result["isError"]:
                _save(self.out, f"tool_returns/{key}-action.json", result)
                page = await self._execute_tool("observe", {}, f"hctx:{ident}:0")
                _save(self.out, f"tool_returns/{key}-observe-0.json", page)
                result = {**result, "isError": page["isError"], "content": result["content"] + page["content"]}
            path = _save(self.out, f"tool_returns/{key}.json", result)
            error = result["isError"]
            self.actions += int(action and not error)
            self.trace.log("tool_return", stage="returned", name=name, call_id=ident, error=error, evidence=path,
                           result_sha256=_digest(json.dumps(result, ensure_ascii=False, sort_keys=True).encode()))
            await observer.finished(ActionOutcome(name, name, args, action, "tool error" if error else None,
                                                  n_actions=self.actions))
        output = slim_interface_result(result, enabled=action or name == "observe")
        wire = text_block(json.dumps(output, ensure_ascii=False))
        return Execution(ToolResult(ident, (wire,), error),
                         notes=({"evidence": path, "arguments": args, "state_changing": action},))

    async def detach(self):
        async with self.lock:
            status = await self.client.request("health")
            self._audit(status)
            _save(self.out, "final_health.json", status)
            if status.get("ok") is not True or status.get("errors"):
                raise GuestError("guest service unavailable at final check")
            if not (await self.client.request("quiesce")).get("ok"):
                raise GuestError("failed to quiesce guest")
            await self._resync()
            events = (await self.client.request("events"))["events"]
            for event in events:
                kind = {"operation_start": "tool_call", "operation_end": "tool_return"}.get(event["event"])
                if kind:
                    raw = event["guest_monotonic_s"]
                    anchor = min(self.anchors, key=lambda a: abs(raw - a["guest_monotonic_s"]))
                    src = dict(clock=CLOCK_GUEST, raw_t=raw, uncertainty_s=anchor["uncertainty_s"])
                    self.records.append((kind, raw + anchor["offset_s"] - self.origin,
                                         dict(stage="guest", name=event["tool"], src=src, **event)))
            _save(self.out, "guest_events.json", events)
            for kind, t, fields in sorted(self.records, key=lambda row: row[1]):
                self.trace.log(kind, t=t, **fields)

    async def _collect(self, index, phase):
        options = {}
        if self.card["type"] == "undo" and self.bases[index]["app"] in ("writer", "calc"):
            options["preserve"] = True
        state = _state(await self.client.request("collect", task=index, phase=phase, timeout=330, **options))
        if options and state["collect_ok"] and not state.get("outside_save") and not isinstance(
                state.get("preservation_documents"), list):
            raise GuestError("missing Office preservation evidence")
        task = self.card["task_id"] if index == 0 else self.card["expect"]["to_task"]
        self.diagnostics.append({"task": task, "phase": phase, "effective_collect": self.bases[index]["collect"],
                                 "collect_ok": state["collect_ok"], "collect_errors": state["collect_errors"]})
        return state

    async def collect_final_state(self):
        audit = await self.client.request("seal")
        self._audit(audit)
        _save(self.out, "cleanup_audit.json", audit)
        if audit.get("ok") is not True or audit.get("errors"):
            raise GuestError("audit guard or reader still active")
        state = await self._collect(0, "final")
        state["initial"] = dict(self.initial[0])
        if len(self.bases) == 2:
            other = await self._collect(1, "final")
            state["initial"]["pair_b"] = self.initial[1]
            state["pair_b"] = dict(other, initial=self.initial[1])
        extra = self.card.get("macos", {}).get("extra_collect")
        if extra is not None and state["collect_ok"]:
            config = extra_config(extra, state, self.file_target)
            state["validation_extra"] = _state(await self.client.request("collect.extra", config=config, timeout=300))
        return FinalState(self.clock.now(), state=state)

    def evidence_error(self, final: FinalState, events) -> str | None:
        """A guard gap, unowned launch or unreadable collection must never become a scored result."""
        from duplexcua.scoring.outcome.guard import guard_gap, launched_by_agent

        if guard_gap(self.trial_metadata):
            return "incomplete execution audit"
        violations = self.trial_metadata.get("guard_policy_violations", ())
        if violations and not launched_by_agent(violations, events):
            return "unattributed execution policy violation"
        for key in ("pair_b", "validation_extra"):
            if key in final.state and final.state[key].get("collect_ok") is not True:
                return f"incomplete {key} collection"
        if final.state.get("collect_ok") is not True:
            return "incomplete final collection"
        return None

    async def close(self):
        try:
            await self.client.close()
        finally:
            await self.provider.close()
