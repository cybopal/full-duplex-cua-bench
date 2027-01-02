"""Argument parsing and dispatch of the ``duplexcua`` command."""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
import traceback
from typing import Any, Callable, Sequence

from .errors import UserError

EXIT_USER_ERROR, EXIT_INTERNAL, EXIT_INTERRUPTED = 2, 70, 130
DESCRIPTION = """DuplexCUA-Bench: evaluate full-duplex voice agents on computer-use tasks.

Typical order:
  duplexcua fetch                         download and verify the dataset
  duplexcua env pull web                  download and verify the Web applications
  duplexcua doctor --suite web --model MODEL.yaml
  duplexcua run --suite web --model MODEL.yaml --tasks quickstart
  duplexcua report

Directories: $DUPLEXCUA_DATA holds the dataset (default ~/.cache/duplexcua/data), $DUPLEXCUA_ENV_DIR the
environment packages (default ~/.cache/duplexcua/env). API keys are read from the environment variable your
model profile names; they are never written to a file.
"""
TASKS_HELP = ("which items: 'all', a subset name defined by the dataset (for example quickstart), item ids "
              "separated by commas, a file with one id per line, or filters type:NAME / app:NAME. "
              "On macOS, 'supported' selects items with setup plans this runtime can use.")

JUDGE_HELP = ("judge for the questions rules cannot decide: a judge profile, 'cache' (replay the stored answers of the judge "
              "this run was last scored with) or 'off' (default; the report is then marked incomplete if a question "
              "is open)")


def _data(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data", metavar="DIR", help="dataset directory (default: $DUPLEXCUA_DATA, else "
                                                      "~/.cache/duplexcua/data)")


def _env_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--env-dir", metavar="DIR", help="environment directory (default: $DUPLEXCUA_ENV_DIR, "
                                                         "else ~/.cache/duplexcua/env)")


def _network(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-port", type=int, metavar="PORT",
                        help="first host port; every application takes a block of 10 (default: 26100)")
    parser.add_argument("--subnet", metavar="CIDR", help="private IPv4 range to carve one /27 per application "
                                                         "from (default: Docker picks the networks)")
    parser.add_argument("--local-image", action="append", default=[], metavar="VARIABLE=sha256:ID",
                        help="use a local image for an image variable of the package (repeatable)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="duplexcua", description=DESCRIPTION,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    parser.add_argument("--debug", action="store_true", help="show a stack trace when a command fails")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("fetch", help="download and verify the dataset",
                       description="Download the dataset from the Hugging Face Hub into the dataset directory, "
                                   "check every file against SHA256SUMS and record the revision. The dataset is "
                                   "gated: accept its terms on the Hub and sign in with `hf auth login` first.")
    p.add_argument("--revision", metavar="REV", help="dataset revision (default: pinned commit, use main for latest)")
    p.add_argument("--from", dest="source", metavar="DIR", help="take the dataset from a local directory instead "
                                                                "of the Hub (links in it are followed)")
    p.add_argument("--suite", default="all", choices=("all", "web", "macos"),
                   help="download the files of one suite only (default: all; web alone saves about 0.4 GB)")
    p.add_argument("--allow-unverified", action="store_true",
                   help="accept a directory without SHA256SUMS (it is recorded as unverified)")
    _data(p)

    p = sub.add_parser("env", help="get, deploy and check the environment of a suite",
                       description="Manage the environment a suite's tasks run in. For the web suite this is a "
                                   "set of application images run with Docker Compose on a Linux amd64 host.")
    env = p.add_subparsers(dest="action", metavar="ACTION", required=True)
    e = env.add_parser("pull", help="download and verify the environment package",
                       description="Download the environment package, verify the image archive against its lock "
                                   "file and remember where it is.")
    e.add_argument("suite", choices=("web", "macos"))
    e.add_argument("--from", dest="source", metavar="DIR", help="use a package directory that is already on this "
                                                                "host instead of downloading")
    e.add_argument("--compose-dir", metavar="DIR", help="directory with <app>/docker-compose.yml, when it "
                                                        "is not inside the package")
    e.add_argument("--repo", metavar="REPO", help="Hub repository of the package")
    e.add_argument("--revision", metavar="REV", help="package revision (official packages default to pinned commits)")
    e.add_argument("--with-sources", action="store_true", help="also download the source code of the applications, "
                                                              "which running them does not need (about 22 GB "
                                                              "instead of 9 GB)")
    e.add_argument("--no-verify", action="store_true", help="skip reading the image archive (checks the lock "
                                                            "file only)")
    _env_dir(e)
    e = env.add_parser("up", help="start the applications",
                       description="Prepare a stopped macOS seed or start one Web compose project per "
                                   "application and record the deployment. `duplexcua run` does this by itself "
                                   "when nothing is deployed.")
    e.add_argument("suite", choices=("web", "macos"))
    e.add_argument("--seed-config", metavar="JSON", help="macOS only. Prepare a private copy of an existing cold seed")
    e.add_argument("--apps", metavar="A,B,...", help="applications to start (default: all of the package)")
    e.add_argument("--no-verify", action="store_true", help="do not re-read the image archive before loading")
    _network(e)
    _env_dir(e)
    e = env.add_parser("down", help="stop the applications and remove their data",
                       description="Take the recorded deployment down, with its volumes.")
    e.add_argument("suite", choices=("web", "macos"))
    e.add_argument("--force", action="store_true", help="forget the deployment record even when a project could "
                                                        "not be taken down")
    _env_dir(e)
    e = env.add_parser("status", help="show the package and the running applications, or the macOS seed")
    e.add_argument("suite", choices=("web", "macos"))
    e.add_argument("--json", action="store_true", help="print JSON")
    _env_dir(e)
    e = env.add_parser("reset", help="restore the seeded state of running applications",
                       description="Lock and reset applications exactly as a trial does. Useful to check a "
                                   "deployment before spending model calls.")
    e.add_argument("suite", choices=("web", "macos"))
    e.add_argument("--apps", metavar="A,B,...", help="applications to reset (default: all deployed)")
    _env_dir(e)

    p = sub.add_parser("doctor", help="check that this host is ready",
                       description="Check the host, dataset and environment. Web checks Docker, ports, networks, "
                                   "disk, memory and the browser. macOS checks the guard in a disposable clone. "
                                   "With --model and --judge, check the model and judge endpoints. Each receives "
                                   "one test request without benchmark content. Providers may bill these "
                                   "requests. Exit status 1 when a check fails.")
    p.add_argument("--suite", choices=("web", "macos"),
                   help="check this host for a suite (default: web; with --model or --judge alone, the host is "
                        "not checked)")
    p.add_argument("--model", metavar="MODEL.yaml", help="model profile to check")
    p.add_argument("--revision", metavar="REV", help="dataset revision this host is expected to hold")
    p.add_argument("--judge", metavar="JUDGE.yaml", help="judge profile to check")
    p.add_argument("--no-probe", action="store_true", help="do not contact the model endpoint and the judge")
    p.add_argument("--verbose", action="store_true",
                   help="when the model endpoint refuses the connection, show the reason the server gave")
    p.add_argument("--base-port", type=int, metavar="PORT", help="first host port you will deploy on (default: 26100)")
    p.add_argument("--subnet", metavar="CIDR", help="private IPv4 range you will deploy in (default: Docker picks)")
    p.add_argument("--protocols", action="store_true", help="list the protocols a model profile can name, and exit")
    p.add_argument("--json", action="store_true", help="print JSON")
    _data(p)
    _env_dir(p)

    p = sub.add_parser("run", help="run tasks with a model, then score",
                       description="Plan a run, run one trial per item, score the run and print the report. An "
                                   "item whose trial fails for a reason outside the model (network, provider) "
                                   "is tried up to 3 times; a run that hits a quota or a limit you set stops and can "
                                   "be continued with --resume. Live trials call your model and may incur charges.")
    p.add_argument("--suite", default="web", choices=("web", "macos"))
    p.add_argument("--model", required=True, metavar="MODEL.yaml", help="model profile (see docs/models.md)")
    p.add_argument("--tasks", required=True, metavar="SPEC", help=TASKS_HELP)
    p.add_argument("--lang", default="en", choices=("en", "zh"), help="language of the items (default: en)")
    p.add_argument("--voice", default="human", choices=("human", "synthetic"),
                   help="recorded speakers or synthesised voices for the simulated user (default: human)")
    p.add_argument("--out", metavar="RUN_DIR", help="run directory (default: runs/<suite>-<model>-<lang>-<time>)")
    p.add_argument("--resume", action="store_true", help="continue the run in --out: skip items that have a "
                                                         "result or no attempts left")
    p.add_argument("--max-cost-usd", type=float, metavar="N",
                   help="stop when the run directory has cost N USD in total (default: no limit; only for protocols that "
                        "know their prices)")
    p.add_argument("--max-connection-seconds", type=float, metavar="N",
                   help="stop when the sessions of the run directory were connected for N seconds in total (default: no "
                        "limit)")
    p.add_argument("--judge", metavar="JUDGE.yaml|off|cache", default="off", help=JUDGE_HELP)
    p.add_argument("--no-probe", action="store_true", help="do not send the judge a test request before the trials")
    p.add_argument("--no-score", action="store_true", help="run the trials only")
    p.add_argument("--keep-env", action="store_true", help="leave applications that this run deployed running")
    _network(p)
    _data(p)
    _env_dir(p)

    p = sub.add_parser("score", help="score a run directory",
                       description="Score every planned item of a run from its recorded trials and write "
                                   "RUN_DIR/scores/. Scoring never contacts the applications or the model.")
    p.add_argument("run_dir", nargs="?", metavar="RUN_DIR", help="run directory (default: the newest under ./runs)")
    p.add_argument("--judge", metavar="JUDGE.yaml|off|cache", default="off", help=JUDGE_HELP)
    p.add_argument("--no-probe", action="store_true", help="do not send the judge a test request first")
    _data(p)

    p = sub.add_parser("merge", help="combine runs with different items into one",
                       description="Combine runs of the same system under the same conditions, for example one run per "
                                   "application, into a new run directory that is scored like any other. The runs are "
                                   "only read.")
    p.add_argument("run_dirs", nargs="+", metavar="RUN_DIR", help="the runs to combine")
    p.add_argument("--out", required=True, metavar="MERGED_DIR", help="new run directory")
    p.add_argument("--prefer", choices=("latest", "first"),
                   help="which trial counts when an item is part of several runs: the one that started last, or the one "
                        "of the run named first; a run with a result always goes before one without (default: such "
                        "runs are refused)")
    p.add_argument("--allow-mismatch", action="store_true",
                   help="merge runs that differ in model, dataset, environment or platform profile, and record the "
                        "differences in the merged plan")

    p = sub.add_parser("report", help="print the results of a scored run",
                       description="Print the five metrics of a scored run and explain what is undecided.")
    p.add_argument("run_dir", nargs="?", metavar="RUN_DIR", help="run directory (default: the newest under ./runs)")
    p.add_argument("--json", action="store_true", help="print scores/report.json instead")

    p = sub.add_parser("tasks", help="list items or show one item",
                       description="Read the items of the local dataset.")
    tasks = p.add_subparsers(dest="action", metavar="ACTION", required=True)
    t = tasks.add_parser("list", help="list item ids, types and applications")
    t.add_argument("--suite", default="web", choices=("web", "macos"))
    t.add_argument("--lang", default="en", choices=("en", "zh"))
    t.add_argument("--tasks", default="all", metavar="SPEC", help=TASKS_HELP + " (default: all)")
    t.add_argument("--json", action="store_true", help="print JSON")
    _data(t)
    t = tasks.add_parser("show", help="print one item card from the local dataset")
    t.add_argument("item_id")
    t.add_argument("--suite", default="web", choices=("web", "macos"))
    t.add_argument("--lang", default="en", choices=("en", "zh"))
    _data(t)
    return parser


# ------------------------------------------------------------------------------------------- commands
def _fetch(a: argparse.Namespace) -> int:
    from . import fetch

    record = fetch.fetch(data=a.data, revision=a.revision, source=a.source, allow_unverified=a.allow_unverified,
                         suite=a.suite)
    where = f"revision {record['revision']} (commit {record['commit']})" if record["commit"] else "a local directory"
    print(f"The dataset from {where} is in place"
          + (f": {record['files']} files verified." if record.get("verified") else " (not verified)."))
    return 0


def _env(a: argparse.Namespace) -> int:
    from . import env

    if a.action == "pull":
        info = env.pull(a.suite, source=a.source, compose_dir=a.compose_dir, repo=a.repo, revision=a.revision,
                        env_root=a.env_dir, verify=not a.no_verify, with_sources=a.with_sources)
        if a.suite == "macos":
            print(f"Verified macOS archive {info['archive']} (SHA-256 {info['sha256']})")
            return 0
        print(f"Environment package ready: {info['root']}")
        print(f"  {len(info['apps'])} applications, interface version {info['env_api']}, lock sha256 {info['lock_sha256']}")
        if info["provision"]:
            print(f"  Note: {', '.join(info['provision'])} is shipped without its software. The first deployment "
                  f"downloads it from its upstream source (a pinned archive) and installs it on this host.")
    elif a.action == "up":
        info = env.up(a.suite, apps=a.apps, base_port=a.base_port, subnet=a.subnet, local_images=a.local_image,
                      env_root=a.env_dir, verify=not a.no_verify, seed_config=a.seed_config)
        if a.suite == "macos":
            print(f"Prepared stopped seed {info['seed']} (service SHA-256 {info['service_digest']})")
            return 0
        for app, url in info["apps"].items():
            print(f"  {app}: {url}")
        print("Take them down with: duplexcua env down web")
    elif a.action == "down":
        apps = env.down(a.suite, env_root=a.env_dir, force=a.force)
        print(f"Taken down: {', '.join(apps)}" if apps else "Nothing was deployed.")
    elif a.action == "status":
        info = env.status(a.suite, env_root=a.env_dir)
        print(json.dumps(info, indent=2) if a.json else env.format_status(info))
    elif a.action == "reset":
        env.reset(a.suite, apps=a.apps, env_root=a.env_dir)
    return 0


def _doctor(a: argparse.Namespace) -> int:
    from . import doctor

    if a.protocols:
        from duplexcua.agents import registry

        print("\n".join(registry.protocols()))
        print("\nEach protocol has an example profile, configs/examples/<protocol>.yaml. "
              "docs/models.md says which one fits your model.")
        return 0
    checks = doctor.doctor(a.suite, model=a.model, data=a.data, revision=a.revision, env_root=a.env_dir,
                           probe=not a.no_probe, judge=a.judge, base_port=a.base_port, subnet=a.subnet,
                           verbose=a.verbose)
    if a.json:
        print(json.dumps([c.__dict__ for c in checks], indent=2))
    else:
        print(doctor.format_checks(checks))
    return 1 if any(c.status == doctor.FAIL for c in checks) else 0


def _run(a: argparse.Namespace) -> int:
    from . import run

    return run.run(suite=a.suite, model=a.model, tasks=a.tasks, language=a.lang, voice=a.voice, out=a.out,
                   resume=a.resume, judge=a.judge, data=a.data, env_root=a.env_dir,
                   base_port=a.base_port, subnet=a.subnet, local_images=a.local_image, keep_env=a.keep_env,
                   score=not a.no_score, max_cost_usd=a.max_cost_usd, max_connection_s=a.max_connection_seconds,
                   probe=not a.no_probe)


def _score(a: argparse.Namespace) -> int:
    from duplexcua.runner.model_profile import load_judge

    from . import judge, report

    run_dir = report.resolve_run(a.run_dir)
    config = load_judge(a.judge, run_dir)
    judge.require(config, not a.no_probe)
    if config.mode == "off":
        print(f"{judge.NO_JUDGE}: duplexcua score {run_dir} --judge JUDGE.yaml\n")
    report.score(run_dir, data=a.data, judge=config)
    print(report.render(run_dir))
    return 0


def _merge(a: argparse.Namespace) -> int:
    from duplexcua.runner.merge import merge_runs, unfinished

    plan = merge_runs(a.run_dirs, a.out, prefer=a.prefer, allow_mismatch=a.allow_mismatch)
    print(f"{len(plan['item_ids'])} items of {len(plan['merged_from'])} runs are in {a.out}")
    left = unfinished(a.out, plan)
    if left:
        print(f"{len(left)} of them have no result yet. If attempts remain, resume the original runs with "
              "duplexcua run ... --resume and merge again")
    if plan.get("merge_mismatch"):
        print(f"warning: the runs differ in {', '.join(plan['merge_mismatch'])}; this is recorded in the plan and "
              f"shown in the report")
    if not any((plan.get("dataset") or {}).get(name) for name in ("sha256sums_sha256", "commit")):
        print("warning: the runs do not record which dataset they used, so this could not be compared")
    print(f"Score it with: duplexcua score {a.out} --judge JUDGE.yaml")
    return 0


def _report(a: argparse.Namespace) -> int:
    from . import report

    run_dir = report.resolve_run(a.run_dir)
    if a.json:
        path = run_dir / report.SCORES_DIR / report.REPORT_FILE
        if not path.is_file():
            raise UserError(f"{run_dir} has no scores yet", f"Score it with: duplexcua score {run_dir}")
        print(path.read_text())
    else:
        print(report.render(run_dir))
    return 0


def _tasks(a: argparse.Namespace) -> int:
    from duplexcua.tasks import Dataset

    from . import tasks

    dataset = Dataset(a.data)
    if a.action == "list":
        items = tasks.rows(dataset, a.suite, a.lang, a.tasks)
        print(json.dumps(items, indent=2) if a.json else tasks.format_rows(items, tasks.subsets(dataset, a.suite)))
    else:
        print(tasks.format_card(tasks.show(dataset, a.suite, a.lang, a.item_id)))
    return 0


COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "fetch": _fetch, "env": _env, "doctor": _doctor, "run": _run, "score": _score, "merge": _merge, "report": _report,
    "tasks": _tasks}


def user_errors() -> tuple[type[BaseException], ...]:
    """Exceptions whose message is meant for the user."""
    from duplexcua.api import CardError, SuiteUnavailable
    from duplexcua.envs.web.package import PackageError
    from duplexcua.envs.web.suite import DeploymentError
    from duplexcua.runner.batch import BatchError
    from duplexcua.runner.merge import MergeError
    from duplexcua.runner.model_profile import ProfileError
    from duplexcua.runner.plan import PlanError
    from duplexcua.runner.voices import VoiceError
    from duplexcua.tasks import DatasetError

    return (UserError, SuiteUnavailable, PackageError, DeploymentError, BatchError, MergeError, ProfileError, PlanError, VoiceError, CardError,
            DatasetError)


def main(argv: Sequence[str] | None = None) -> int:
    # Progress must appear line by line when the output goes to a pipe or a file (`... | tee run.log`) too;
    # Python would otherwise hold it back until several kilobytes are waiting.
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError, OSError):
            stream.reconfigure(line_buffering=True)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        from duplexcua import __version__

        print(f"duplexcua {__version__}")
        return 0
    if args.command is None:
        parser.print_help()
        return EXIT_USER_ERROR
    try:
        return COMMANDS[args.command](args)
    except KeyboardInterrupt:
        print("\nInterrupted." + (" Continue the run with the same arguments and --resume."
                                  if args.command == "run" else ""), file=sys.stderr)
        return EXIT_INTERRUPTED
    except BrokenPipeError:
        return 0
    except Exception as exc:
        if args.debug:
            traceback.print_exc()
        if isinstance(exc, user_errors()):
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_USER_ERROR
        print(f"internal error: {type(exc).__name__}: {exc}\nThis is a defect in duplexcua, not in your setup. "
              f"Run the command again with `duplexcua --debug ...` and report the stack trace.", file=sys.stderr)
        return EXIT_INTERNAL


def run_cli(argv: Sequence[str] | None = None) -> Any:
    """Entry point of the ``duplexcua`` console script."""
    sys.exit(main(argv))
