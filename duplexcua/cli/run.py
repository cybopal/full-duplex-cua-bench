"""``duplexcua run``: plan a run, run its trials, score it and print the report."""
from __future__ import annotations

import datetime
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping

from duplexcua.api import AgentSession
from duplexcua.runner import model_profile
from duplexcua.runner.batch import LEDGER_FILE, RUN_FILE, Batch, BatchError, run_lock
from duplexcua.runner.budget import RunLimits, Spent, read_spent
from duplexcua.runner.plan import PLAN_FILE, build_plan, check_resume, dataset_identity, read_plan, write_plan
from duplexcua.runner.voices import bind_voices
from duplexcua.tasks import Dataset, data_root

from . import report
from .tasks import select_items
from .env import parse_local_images, parse_subnet, require_linux, require_web
from .errors import UserError
from .host import preflight
from .hub import file_sha256
from .judge import NO_JUDGE, require

LANGUAGES = ("en", "zh")
RUNS_DIR = "runs"


def default_out(suite: str, name: str, language: str, now: datetime.datetime | None = None) -> Path:
    now = now or datetime.datetime.now()
    label = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "model"
    return Path(RUNS_DIR) / f"{suite}-{label}-{language}-{now:%Y%m%d-%H%M%S}"


def prepare_out(out: Path, resume: bool) -> None:
    """Create the run directory, or check that it may be continued."""
    has_plan = (out / PLAN_FILE).is_file()
    if resume:
        if not has_plan:
            raise UserError(f"{out} holds no run to resume (no {PLAN_FILE})",
                            "Start the run without --resume, or pass the directory of the earlier run with --out.")
        return
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise UserError(f"{out} already exists and is not empty",
                        "Continue that run with --resume, or choose another directory with --out."
                        if has_plan else "Choose a new or empty directory with --out.")
    out.mkdir(parents=True, exist_ok=True)


def run_limits(max_cost_usd: float | None, max_connection_s: float | None,
               profile: model_profile.ModelProfile) -> RunLimits:
    """The limits of the options. Raises :class:`UserError` for one that could never take effect."""
    for option, value in (("--max-cost-usd", max_cost_usd), ("--max-connection-seconds", max_connection_s)):
        if value is not None and not 0 < value < math.inf:
            raise UserError(f"{option} must be a positive number")
    if max_cost_usd is not None and not profile.reports_cost:
        raise UserError(f"--max-cost-usd cannot be kept: the {profile.protocol} protocol, as configured, does not know its "
                        f"prices", "Limit the time instead (--max-connection-seconds N), and set a spending limit at your "
                                   "provider.")
    return RunLimits(max_cost_usd, max_connection_s)


def limits_text(limits: RunLimits) -> str:
    parts = [f"{limits.max_cost_usd:g} USD"] if limits.max_cost_usd is not None else []
    parts += [f"{limits.max_connection_s:g} s of connection time"] if limits.max_connection_s is not None else []
    return " and ".join(parts) or "none"


def earlier_limits(run_dir: Path) -> RunLimits:
    """The limits the last invocation of a run had."""
    try:
        return RunLimits(**json.loads((run_dir / RUN_FILE).read_bytes())["limits"])
    except (OSError, ValueError, KeyError, TypeError):
        return RunLimits()


def higher_limit(limits: RunLimits, used: Spent) -> str:
    """The options with which a run that reached a limit could go on: twice what it has used, as an example."""
    options = []
    if limits.max_cost_usd is not None:
        spent = used.cost_usd or 0.0
        value = limits.max_cost_usd if spent < limits.max_cost_usd else 2 * spent
        options.append(f"--max-cost-usd {math.ceil(value * 100) / 100:g}")
    if limits.max_connection_s is not None:
        spent = used.connection_s
        value = limits.max_connection_s if spent < limits.max_connection_s else 2 * spent
        options.append(f"--max-connection-seconds {math.ceil(value)}")
    return " ".join(options)


def _macos_runtime(root, plans, voice, env_root):
    from duplexcua.envs.macos import image
    from duplexcua.envs.macos.suite import MacosRuntime

    try:
        image.check_host(Path.home())
        _, config = image.verified_deployment(env_root)
        return MacosRuntime(deployment=config, dataset=root, bases=plans, source=voice)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise UserError(str(exc), "Prepare a seed with duplexcua env up macos and run duplexcua doctor --suite macos.") from exc


class _WebEnvironment:
    """The Web deployment of one run: the recorded one, or one started for the run and taken down after."""

    def __init__(self, cards: list[Mapping[str, Any]], *, env_root: str | None, base_port: int | None,
                 subnet: str | None, local_images: list[str], keep: bool, log: Callable[[str], None]) -> None:
        from duplexcua.envs.web import suite as web

        self.web, self.env_root, self.log, self.keep = web, env_root, log, keep
        self.apps = list(dict.fromkeys(card["app"] for card in cards))
        self.options = {"base_port": base_port, "subnet": subnet, "local_images": local_images}
        self.deployment = web.load_deployment(env_root)
        self.owned = self.deployment is None
        if self.owned:
            self.package = web.registered_package(env_root)
            missing = sorted(set(self.apps) - set(self.package.apps))
            if missing:
                raise UserError(f"the environment package does not contain: {', '.join(missing)}",
                                "Select other tasks, or get a package that has these applications.")
            require_linux("running Web trials")
            parse_subnet(subnet)
            preflight(self.package, self.apps, base_port, web.run_command, "the same command with")
            self._identity = {"package": self.package.identity()}
            if local_images:
                self._identity["local_images"] = parse_local_images(local_images)
        else:
            missing = sorted(set(self.apps) - set(self.deployment.apps))
            if missing:
                wanted = ",".join(sorted(set(self.deployment.apps) | set(missing)))
                raise UserError(f"the selected items need application(s) that are not deployed: {', '.join(missing)}",
                                f"Deploy them: duplexcua env down web && duplexcua env up web --apps {wanted}")
            self._identity = self.deployment.identity()

    def identity(self) -> dict[str, Any]:
        return self._identity

    def start(self) -> Any:
        """Deploy if needed and return the suite runtime."""
        if self.owned:
            from .env import up

            self.log(f"Deploying {len(self.apps)} application(s) for this run: {', '.join(self.apps)}")
            up("web", apps=",".join(self.apps), env_root=self.env_root, log=self.log, **self.options)
            self.deployment = self.web.load_deployment(self.env_root)
        return self.web.WebRuntime(self.deployment)

    def stop(self) -> None:
        if self.owned and self.deployment is not None and not self.keep:
            self.log("Taking the applications down")
            try:
                self.web.teardown(self.env_root)
            except (self.web.DeploymentError, subprocess.SubprocessError, OSError) as exc:
                self.log(f"warning: {exc}")


def run(*, suite: str, model: str, tasks: str, language: str = "en", voice: str = "synthetic",
        out: str | None = None, resume: bool = False, jobs: int = 1, judge: str | None = None,
        data: str | None = None, env_root: str | None = None, base_port: int | None = None,
        subnet: str | None = None, local_images: list[str] | None = None, keep_env: bool = False,
        score: bool = True, max_cost_usd: float | None = None, max_connection_s: float | None = None,
        probe: bool = True, runtime: Any = None, session_factory: Callable[[], AgentSession] | None = None,
        log: Callable[[str], None] = print) -> int:
    """Plan, run, score. Returns the process exit status: 0 when every planned item has a result or a final
    failure record, 3 when the run stopped early (no access to the model, a limit of the run, or a rate limit of a
    protocol that stops there), 4 when items were not tried again (a failure inside the benchmark's own code, or a server
    that broke its protocol).

    ``max_cost_usd`` and ``max_connection_s`` limit what the run directory uses in total. ``probe``: send a live judge
    one harmless test request before the trials.

    ``runtime`` and ``session_factory`` replace the deployment and the model sessions (tests).
    """
    if suite == "macos":
        if language != "en":
            raise UserError("the macOS suite requires --lang en")
        if base_port is not None or subnet or local_images or keep_env:
            raise UserError("--base-port, --subnet, --local-image and --keep-env apply to Web deployments only")
        if jobs != 1:
            raise UserError("macOS runs one trial at a time, use --jobs 1")
    else:
        require_web(suite)
    if jobs != 1:
        raise UserError("--jobs: this version runs one trial at a time",
                        "For several workers, deploy once with `duplexcua env up web` and start one run per "
                        "application (--tasks app:NAME), each with its own --out: runs on one deployment never "
                        "use the same application at the same time. Combine them with `duplexcua merge`.")
    if language not in LANGUAGES:
        raise UserError(f"--lang must be one of {', '.join(LANGUAGES)}")
    profile = model_profile.load_model_profile(model)
    for warning in profile.warnings:
        log(f"warning: {warning}")
    variable = profile.api_key_env
    if session_factory is None:
        if profile.warnings:
            raise UserError(f"{model} still points at a placeholder host", "Put your server's address in the profile.")
        variable, is_set, named = model_profile.credential(profile)
        if variable and not is_set and named:
            raise UserError(f"the environment variable {variable} is not set",
                            f"The model profile reads the API key from it: export {variable}=...")
    limits = run_limits(max_cost_usd, max_connection_s, profile)
    judge_config = model_profile.load_judge(judge)
    if suite != "macos":
        require(judge_config, probe)
    root = data_root(data)
    dataset = Dataset(root)
    cards = dataset.cards(suite, language)
    environment = None
    if suite == "macos":
        from duplexcua.envs.macos.suite import setup_problem
        from duplexcua.envs.macos.plans import load_plans
        from duplexcua.envs.macos.clips import bind_clips

        plans = load_plans(root)
        item_ids = select_items(dataset, suite, language, tasks, plans=plans)
        base_tasks = dataset.base_tasks(suite)
        unsupported = [(i, problem) for i in item_ids if (problem := setup_problem(cards[i], plans, base_tasks))]
        if unsupported:
            item, problem = unsupported[0]
            raise UserError(f"{len(unsupported)} unsupported macOS item(s), including {item} ({problem})",
                            "List runnable items with duplexcua tasks list --suite macos --tasks supported.")
        voices = bind_clips(root, voice, {i: cards[i] for i in item_ids})
        runtime = runtime or _macos_runtime(root, plans, voice, env_root)
        log(f"macOS selection covers {len(item_ids)} of {len(cards)} items.")
    else:
        item_ids = select_items(dataset, suite, language, tasks)
        voices = bind_voices(root, suite, language, voice, cards, item_ids)
    if runtime is None:
        environment = _WebEnvironment([cards[i] for i in item_ids], env_root=env_root, base_port=base_port,
                                      subnet=subnet, local_images=list(local_images or []), keep=keep_env, log=log)
        identity = environment.identity()
        from duplexcua.envs.web.profile import WEB_PROFILE as platform_profile
    else:
        identity, platform_profile = runtime.identity(), runtime.profile
    platform_profile = profile.platform_profile(platform_profile)
    item_cap = platform_profile.budget.trial_cap_usd if profile.reports_cost else None
    factory = session_factory or profile.create_session
    # The adapter name a trial records is the protocol of its session; constructing one opens no connection.
    adapter = profile.protocol
    if session_factory is None:
        info = profile.create_session().info
        adapter = info.protocol
        if suite == "macos":
            from duplexcua.runner.link import LocalVoiceLink

            try:
                LocalVoiceLink.validate_audio(info, platform_profile.audio)
            except ValueError as exc:
                raise UserError(str(exc), "Use a protocol compatible with macOS queued audio.") from exc
    if suite == "macos":
        # Even a local dataset without a fetch receipt must match the original setup on resume.
        identity = {**identity, "setup_sha256": file_sha256(root / "env/macos/plans.json"),
                    "base_tasks_sha256": file_sha256(root / "tasks/macos/base_tasks.json"),
                    "items_sha256": file_sha256(root / "tasks/macos/en.jsonl")}
        require(judge_config, probe)
    plan = build_plan(suite=suite, language=language, voice=voice, tasks=tasks, item_ids=item_ids,
                      model=profile.public(), model_digest=profile.digest(), adapter=adapter, system=profile.name,
                      profile=platform_profile, dataset=dataset_identity(root), environment=identity,
                      voice_binding=voices.record, item_cost_cap_usd=item_cap)
    plan["suite_size"] = len(cards)
    if plan["dataset"]["verified"] is not True:
        log("warning: the dataset directory was not fetched and verified with `duplexcua fetch`; its revision "
            "is not recorded with this run")
    out_dir = Path(out) if out else default_out(suite, profile.name, language)
    prepare_out(out_dir, resume)
    with run_lock(out_dir):
        if resume:
            saved = read_plan(out_dir)
            check_resume(saved, plan)
            plan = saved
        else:
            write_plan(out_dir, plan)
        if not out:
            report.remember_run(out_dir)
        log(f"Run directory: {out_dir}")
        log(f"{len(item_ids)} item(s), {language}, {voice} voice, model {profile.name} ({adapter})")
        log(f"Limits of this run: {limits_text(limits)}")
        if resume:
            log(f"Used so far: {read_spent(out_dir / LEDGER_FILE)}")
            if limits == RunLimits() != earlier_limits(out_dir):
                log(f"Note: the run had a limit before ({limits_text(earlier_limits(out_dir))}); now it has none")
        if item_cap is not None:
            log(f"An item that costs more than {item_cap:g} USD ends there and is scored as it is")
        if judge_config.mode == "off":
            log(f"{NO_JUDGE}: duplexcua score {out_dir} --judge JUDGE.yaml")
        meta = {"code": plan["code"], "dataset": plan["dataset"], "model_config_sha256": plan["model_config_sha256"],
                "platform_profile_sha256": plan["platform_profile_sha256"], "env_package": plan["environment"]}
        try:
            if environment is not None:
                runtime = environment.start()
            batch = Batch(out_dir, plan, cards, runtime=runtime, session_factory=factory,
                          libraries=voices.libraries,
                          effect_field_tiers=dataset.effect_field_tiers(suite) if suite == "web" else None,
                          meta=meta, profile=platform_profile, limits=limits, log=log, credential_env=variable)
            try:
                result = batch.run(resume=resume)
            except BatchError as exc:
                check = "doctor --suite macos" if suite == "macos" else "env status web"
                raise UserError(str(exc), f"The run can be continued with --resume once the environment works: "
                                          f"check it with `duplexcua {check}`.") from None
        finally:
            if environment is not None:
                environment.stop()
        log("")
        log(f"Trials: {len(result.completed)} completed, {len(result.failed)} without a result, "
            f"{len(result.skipped_done) + len(result.skipped_exhausted)} skipped, "
            f"{len(result.not_started)} not started")
        used = read_spent(out_dir / LEDGER_FILE)
        log(f"Used by this run so far: {used}")
        if result.stopped:
            log(f"The run stopped early: {result.stopped}")
        if result.limit_reached:
            log(f"Continue it with the same arguments and a higher limit, for example: --out {out_dir} --resume "
                f"{higher_limit(limits, used)}\nThe limit covers everything the run has used, earlier invocations "
                f"included. Without the option there is no limit.")
        elif result.stopped:
            log(f"Continue it later with the same arguments and: --out {out_dir} --resume")
        if result.client_errors:
            log(f"{len(result.client_errors)} item(s) failed inside the benchmark's own code and were not tried "
                f"again: {', '.join(result.client_errors[:5])}{' ...' if len(result.client_errors) > 5 else ''}. "
                f"See trials/<item>/attempts/<n>/failure.json; please report this.")
        if result.protocol_errors:
            log(f"{len(result.protocol_errors)} item(s) were not tried again because the model's server sent "
                f"something its protocol does not allow: {', '.join(result.protocol_errors[:5])}"
                f"{' ...' if len(result.protocol_errors) > 5 else ''}. See trials/<item>/attempts/<n>/failure.json.")
        if score:
            report.score(out_dir, data=data, judge="cache" if judge == "cache" else judge_config)
            log("")
            log(report.render(out_dir))
    return result.exit_code
