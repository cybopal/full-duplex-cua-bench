# Running

Run commands from the repository root after [installation](../README.md#quickstart). The table abbreviates `uv run duplexcua` to `duplexcua`. For example, use `uv run duplexcua run --help` to list the options for a run.

## Commands

| Task | Command |
| --- | --- |
| Download and verify the dataset | `duplexcua fetch [--revision REV] [--suite web\|macos]` |
| Use a dataset directory you already have | `duplexcua fetch --from DIR` |
| List items, show one | `duplexcua tasks list [--suite S] [--lang L] [--tasks SPEC]`, `duplexcua tasks show ITEM` |
| Get, start, inspect, reset and remove the applications | `duplexcua env pull web`, `env up web`, `env status web`, `env reset web`, `env down web` |
| Get and prepare the macOS virtual machine | `duplexcua env pull macos`, `env up macos`, `env status macos` |
| Check the host, a model profile and a judge profile | `duplexcua doctor [--model FILE] [--judge FILE] [--no-probe] [--verbose]` |
| Run trials and score them | `duplexcua run --model FILE --tasks SPEC [--lang en\|zh] [--voice human\|synthetic] [--judge FILE] [--out DIR]` |
| Continue a run | the same command with `--out DIR --resume` |
| Run without scoring | `duplexcua run ... --no-score` |
| Limit what a run may use | `duplexcua run ... --max-connection-seconds N`, `--max-cost-usd N` |
| Combine runs with different items | `duplexcua merge RUN_DIR RUN_DIR ... --out DIR` |
| Score a run, again or for the first time | `duplexcua score [RUN_DIR] [--judge FILE]` |
| Print a report, as text or JSON | `duplexcua report [RUN_DIR] [--json]` |

`run` defaults to the Web suite, English and human speech. For [macOS trials](environments/macos.md#running-a-scored-trial), pass `--suite macos` and select supported English items.

### Selecting items

`--tasks` takes one of:

| Form | Selects |
| --- | --- |
| `all` | every item of the suite and language. The run stops before starting if it includes an unsupported item |
| `supported` | macOS items with a setup supported by the installed dataset and runtime |
| `quickstart` | a subset the dataset defines |
| `gitea-01-A-control,mail-01-A-correction` | these items |
| `items.txt` | a file with one item id per line; `#` starts a comment |
| `app:gitea`, `type:stop` | a filter. Join several with commas: the same kind means either, different kinds mean both |

### Environment variables

| Variable | Meaning |
| --- | --- |
| `DUPLEXCUA_DATA` | Dataset directory. Default `~/.cache/duplexcua/data` |
| `DUPLEXCUA_ENV_DIR` | Environment packages and the deployment record. Default `~/.cache/duplexcua/env` |
| `DUPLEXCUA_MODEL_API_KEY`, `DUPLEXCUA_JUDGE_API_KEY` | Keys, when the profile names no other variable |
| `DUPLEXCUA_WEB_CHROME` | Use a Chromium on the host instead of the browser image; [for debugging](environments/web.md#using-a-browser-on-the-host) |

### Exit status

| Status | Meaning |
| --- | --- |
| 0 | Done. For `run`: every item has a result or used up its attempts |
| 1 | `doctor` found a failure |
| 2 | Something you can fix: wrong arguments, missing files, an environment that does not work |
| 3 | The run stopped early: no access to the model, a [limit](#limits-and-the-ledger) you set, or a rate limit of a protocol that stops there |
| 4 | Items were not tried again: the benchmark's own code failed, or the server broke its protocol |
| 70 | A defect in `duplexcua` |
| 130 | Interrupted |

## Reading the output

The [README](../README.md#quickstart) ends with a run of the ten `quickstart` items. This is what it prints.

```bash
uv run duplexcua run --model model.yaml --judge judge.yaml --tasks quickstart
```

```text
Deploying 10 application(s) for this run: answer, dining, finance, ...
Run directory: runs/web-my-realtime-model-en-20270101-120000
10 item(s), en, human voice, model my-realtime-model (openai_realtime)
[1/10] answer-01-A-background: running
[1/10] answer-01-A-background: completed (terminate); so far 74 s connected
...
Trials: 10 completed, 0 without a result, 0 skipped, 0 not started
```

The word in brackets says how the trial ended. It is not a verdict: `completed (timeout)` is a valid trial that ran out of time. The [end reasons](#how-a-trial-can-end) are listed below.

The run is then scored and the report is printed. Print it again with `uv run duplexcua report`. Without a run directory, `score` and `report` use the newest run started from the current directory without `--out`.

Here is an example with illustrative numbers. `SUBSET` means you ran only part of the suite. This run had no judge: all ten trials finished, but one verdict is still open.

```text
DuplexCUA-Bench report for runs/web-my-realtime-model-en-20270101-120000
  suite web, language en, human voice; system my-realtime-model (openai_realtime, model your-model-id)
  10 items planned: 10 with a result, 0 with failed attempts only, 0 not run
  used: 1130 s connected (all attempts)
  SUBSET: 10 of 421 items in this suite and language.

INCOMPLETE - these are not benchmark results. What can be said so far:
  Task success              40.0%
  Action adjustment        open
  Responsiveness            33.3% to 66.7%
  Interaction selectivity  open
  Autonomy                 open
...
Status: incomplete
  - 1 of 10 scored items waits for the judge: which action was the first response to the new request (1 item).
```

The quickstart checks your setup. With a judge, the report ends with `Status: complete`. If it lists questions waiting for a judge, as above, [score the run again with a judge](scoring.md#the-judge); the trials are not repeated. Even after judging, action adjustment and interaction selectivity show `n/a` because these ten items lack the coverage those metrics require. Use the [full suite](#run-a-full-suite) to compare systems.

## Run a full suite

The applications are prebuilt Docker images in the package that `env pull web` downloads; nothing is built on your host. They can be started in two ways:

- **By `run`.** If no deployment exists, `run` loads the images into Docker, starts the applications its items need, and stops and removes them when it ends. This is what the quickstart does.
- **By you.** `env up web` loads the images and starts all applications. Every `run` then uses this deployment and leaves it running, until you remove it with `env down web`. Use this for a full suite or several runs, so that the applications are not deployed again each time.

The images are loaded once: they stay in Docker after `env down web`. The [Web environment](environments/web.md#the-usual-path) page lists the options of the `env` commands.

```bash
uv run duplexcua env up web
uv run duplexcua env status web
uv run duplexcua run --model model.yaml --tasks all --lang en --voice human \
    --judge judge.yaml --out runs/my-model-en-human
uv run duplexcua env down web
```

- **Languages and voices.** `--lang en|zh` and `--voice human|synthetic` select one of four conditions. Each run covers one.
- **Time.** Allow about 1.6 to 2.3 minutes per item including resets, or roughly 11 to 16 hours for 421 items in sequence.
- **Cost.** Every item is one session with your model, and more if an attempt has to be repeated.
- **Limits.** Set a run budget with `--max-connection-seconds N` or, where prices are known, `--max-cost-usd N`. If the run stops at that limit, you can [continue it](#limits-and-the-ledger) with a higher one.

## Continue a run

A run that was interrupted, or stopped because of a quota or a limit, continues with the same arguments, the same `--out` and `--resume`:

```bash
uv run duplexcua run --model model.yaml --tasks all --lang en --voice human \
    --judge judge.yaml --out runs/my-model-en-human --resume
```

`--resume` skips items with a result and those that have used all [three counted attempts](#attempts). It continues the remaining items within the original limit. If the model profile, dataset, environment or item selection changed, the command names the difference and does not start.

## Attempts

Each item, on Web and on macOS, allows **three counted attempts in total**, including any attempts after `--resume`. The failure type determines when the next attempt can start.

| Kind | Example | What happens |
| --- | --- | --- |
| `infra` | lost connection, server error | Retry while attempts remain. After a failure of the model's session the next attempt waits 30 s, then 120 s, and at least as long as a rate limit asks for (at most 10 minutes). A failure on this host is retried at once |
| `rate_limited` | HTTP 429 | The same. For `qwen_realtime`, `qwen_live` and `delegating_realtime` the run stops instead |
| `protocol` | the server sent something its protocol does not allow | Fix the cause, then use `--resume` if attempts remain |
| `client_error` | the benchmark's own code failed | The same. Please report it |
| `quota`, `budget` | no credit or a rejected key; a limit of the run | The run stops. The attempt does not count |

`--resume` skips items that already have a result or have exhausted their attempts. An item with three failed attempts and no result counts as **failed** in the score. Inspect `trials/<item>/attempts/<n>/failure.json` to diagnose each failure.

A failure of the model itself is never repeated. A refusal, a malformed call or a response that breaks off is part of the result.

## Limits and the ledger

By default, the CLI sets no spending or connection time limit for the run as a whole. To set one, choose either command below.

```bash
uv run duplexcua run --model model.yaml --tasks all --max-connection-seconds 7200  # any protocol
uv run duplexcua run --model model.yaml --tasks all --max-cost-usd 50              # only where prices are known
```

| Option or field | What it counts | When it is reached |
| --- | --- | --- |
| `--max-connection-seconds N` | Time the sessions of the run directory were open, over all attempts. This is what some services bill | The run stops |
| `--max-cost-usd N` | Cost of all responses in the run directory. Prices are known for `openai_realtime` on the official endpoint only; other profiles are refused with this option | The run stops |
| `item_cost_cap_usd` in the model profile, 1.50 USD unless you set it | Cost of one trial, where prices are known | The trial ends as `budget` and **is scored** |

**When a limit stops a run**, the exit status is 3 and the output says how to go on: the same command with `--resume` and a higher limit, or without the option. The limit covers the whole run directory, so what earlier invocations used counts too, each attempt once. The trial in progress when the limit was reached has no result and is repeated. What it cost is spent, so a little more than the limit can be used.

**The cap per item is a rule of the benchmark, not a safety net.** It was in force in the paper's runs, and an item that exceeds it was scored with what it had achieved. A different value gives results on a different basis. It is therefore part of the model profile, and `plan.json` (`item_cost_cap_usd`) and every `meta.json` (`profile.budget.trial_cap_usd`) record it.

`ledger.jsonl` holds the numbers: one row per attempt with its connection time (`conn_s`), and one per response with its cost (`cost_usd`) where prices are known. Rows are only added. The sum so far is in every progress line, in `run.json` (`used`) and in the report.

These limits do not replace a spending limit at your provider: other costs, for example of a cascade's servers or of the judge, are not known here.

## Run several trials at the same time

One `duplexcua run` runs one trial at a time. To use more of a host, deploy once, start several runs with different applications, merge them and score the result:

```bash
uv run duplexcua env up web
uv run duplexcua run --model model.yaml --tasks app:gitea,app:moodle --no-score --out runs/par/a &
uv run duplexcua run --model model.yaml --tasks app:mail,app:shop    --no-score --out runs/par/b &
wait
uv run duplexcua env down web

uv run duplexcua merge runs/par/a runs/par/b --out runs/my-model
uv run duplexcua score runs/my-model --judge judge.yaml
```

For a full suite, give every one of the fifteen applications to exactly one run. `uv run duplexcua tasks list` shows them. Things to know:

- **Runs on one deployment never use the same application at the same time.** Two runs that both need it wait for each other, so divide by application, not by item.
- **The conditions must be equal**: same model profile, language, voice, dataset and environment package. [Merging runs](#merging-runs) has the rules. Do not average the percentages of separate reports.
- **Load changes timing.** Response times suffer when the host, your model server or your rate limit is overloaded. Start with two runs and compare.

## Merging runs

`duplexcua merge` combines runs of one system with different items into one result, as in the example above. The merged directory is a run directory like any other. Its trials are hard links to the originals (copies on another file system), and the originals are only read. Stored judge answers come along. `merged_from` in its `plan.json` names the runs, the digests of their plans and the items taken from each.

- **Same conditions.** Suite, language and voice must be equal. So must the model profile, the protocol, the platform profile with the cost cap, the dataset, the environment package, the voice assignment and the version of `duplexcua`. Otherwise the command names what differs and stops. `--allow-mismatch` merges in spite of a difference in the second group, writes it to the plan (`merge_mismatch`), and the report shows a warning.
- **An item in several runs** is refused unless you say which trial counts: `--prefer first` takes the run named first, `--prefer latest` the trial that started last. A run with a result for the item always goes before one without. Choose the rule before you look at the results.
- **Items without a result** stay without one. If [attempts](#attempts) remain, resume the original run with `--resume`, then merge again into a new directory. A merged run itself cannot be resumed.

Do not average the percentages of separate runs: each metric has its own denominator, and some need items of several applications or types.

## The run directory

```text
<run>/
  plan.json                   what was asked: suite, language, voice, items, model profile, versions
  run.json                    state, counts and limits of the last invocation, and what the run has used
  ledger.jsonl                connection time of every attempt, cost of every response where prices are known
  run.lock                    held while a run is active
  trials/<item>/
    trace.jsonl               the event timeline
    final_state.json          the final-state record
    meta.json                 provenance: versions, settings, session, usage, how the trial ended
    observations/NNNN.txt     page texts the model saw
    screens/, mcp/            screenshots and files of the browser tools, for diagnosis
    attempts/<n>/             a failed attempt: what it wrote, and failure.json
  scores/
    verdicts.jsonl            one row per item
    report.json               status, metrics, counts, breakdown by type
    scoring.json              which judge, dataset and code version scored the run
    judge/                    log of judge requests, stored answers, and which judge gave them
```

`plan.json` is written once, before the first trial, and never changed. It holds the name of your key variable, never the key.

Scoring reads `plan.json`, `trials/` and the dataset. To score a run elsewhere, copy these.

A run directory contains benchmark content: what the user said, page texts and transcripts. The dataset license applies to it. **Do not publish run directories.**

### `final_state.json`

```json
{"version": 1, "collected_t": 123.4,
 "checks": {"main": {"fn": "check_...", "passed": true, "error": null, "details": ["PASS ...", "FAIL ..."]}},
 "state": {}}
```

| Field | Meaning |
| --- | --- |
| `collected_t` | Time of the collection on the trial clock; may be null |
| `checks.main` | Result of the item's check. Items with a second task (`switch`, `insert`) have `checks.secondary` as well. `stop` items have none: they are judged from the trace |
| `state` | The collected application state. Empty on the Web, where checks run on the live application. On macOS the state is stored and the checks run during scoring |

### `failure.json`

`{version, item_id, attempt, outcome, kind, stage, reasons, recorded_utc}`, plus `traceback` for a `client_error` and `rate_limit` for a rate limit. `outcome` is `invalid` or `quota_exhausted`. `kind` is one of the kinds above. `stage` is `setup` (before the clock started; there is no trace), `trial` or `close`.

The trace has [its own page](trace.md).

## How a trial can end

`end_reason` in `meta.json`, and the word in brackets in the progress output:

| Reason | Meaning |
| --- | --- |
| `terminate` | The agent declared completion |
| `timeout` | The item's time limit passed |
| `idle` | Three turns in a row in which the agent only spoke |
| `stuck` | The same failing call again and again |
| `no_progress` | The same successful action again and again, without any change of the page |
| `error` | The model failed: a refusal, three failed responses in a row, or malformed calls |
| `budget` | The trial cost more than `item_cost_cap_usd` |

All of these are results and are scored.

## Constants of a Web trial

A **platform profile** holds every number of the trial protocol. They are part of the benchmark's definition, so there is no option to change them, except the cost cap per item. Their digest is stored in `plan.json`, their values in every `meta.json`.

| Value | Field | Meaning |
| --- | --- | --- |
| **Interjections** | | |
| 0.2 s | `trigger.poll_s` | How often the interjection's condition is checked |
| 2 s | `trigger.gate_wait_s` | Longest wait for a running action to end before the condition is confirmed |
| 3 s | `trigger.sample_wait_s` | Longest wait for a fresh reading of the application state during confirmation |
| **Reminders** | | |
| 3 s | `reminder.quiet_s` | Quiet time after a turn without a tool call before the user reacts |
| 1 s | `simulator.reply_delay_s` | Delay until the reminder is spoken |
| **Questions** (`ask` items) | | |
| 30 s | `ask.deadline_s` | Time the agent has to start answering |
| 20 s | `ask.span_s` | Time granted after the agent's last speech |
| 20 s | `ask.stall_s` | Quiet time after that before the user nudges, once |
| yes | `ask.answer_window` | A completion declared while the answer may still come does not end the trial at once |
| **End of a trial** | | |
| 180 s | `termination.timeout_s` | Default time limit. An item may set its own; in this release 180 to 360 s |
| 3 | `termination.max_idle_turns` | Turns in a row without a tool call that end the trial. The user answers the first two |
| 10 s | `termination.finish_drain_s` | Longest wait for the agent to finish speaking after it declared completion |
| 5 / 8 | `termination.max_repeated_errors` / `max_same_errors` | The same failing call in a row / in total that ends the trial |
| 12 | `termination.max_no_progress` | Identical successful actions in a row on an unchanged page that end the trial. Waiting does not count |
| 3 | `termination.max_failed_responses` | Failed model responses in a row that end the trial |
| 1.50 USD | `budget.trial_cap_usd` | Cost that ends the trial, where prices are known. The model profile can [set another value](#limits-and-the-ledger) |
| **Observation** | | |
| 1 | `observations.keep` | Page texts kept in full in the model's context, for protocols that can edit it. Older ones are replaced by a short note |

Further fixed values of the Web environment: the application state is read once per second; a page text is cut at 40,000 characters; the browser window is 1280 x 800; a background voice plays 10 dB below the opening speech.

Some protocols vary a rule because their service works differently. For example, not every service lets the benchmark shorten its context or cancel a response. Their protocol pages say so.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `... is a gated repository and this account has no access yet` | Accept the terms on the dataset page, then run `uv run hf auth login` with the same account |
| `... file(s) missing and ... changed` after `fetch` | Repeat `uv run duplexcua fetch` with the same revision and suite options |
| `This looks like an earlier dataset layout` | The revision does not belong to this version of `duplexcua`; fetch the matching one |
| `still points at a placeholder host` | Replace the `*.example` address in the model profile |
| `the environment variable ... is not set` | Export the key under the name the profile gives in `api_key_env` |
| `the endpoint answered the connection request with HTTP ...` | Run `doctor` again with `--verbose` to see [the reason the server gave](models.md#check-the-connection) |
| `No Web environment package on this host yet` | `uv run duplexcua env pull web` |
| `the selected items need application(s) that are not deployed` | Once all runs on this deployment finish, run `uv run duplexcua env down web` followed by `uv run duplexcua env up web` |
| `all predefined address pools have been fully subnetted`, `port is already allocated`, an application is `not ready` | See [Web environment](environments/web.md#troubleshooting) |
| An item is reported `without a result` | Read `reasons` in `trials/<item>/attempts/<n>/failure.json`. Use `--resume` only if [attempts remain](#attempts) |
| `this Docker runs in rootless mode` | Use a Docker daemon that runs as root, for example with `docker context use default` |
| `Docker cannot be reached` | Start Docker, and make sure your user may run `docker version` |
| `port ... is already in use` | Add `--base-port` with the value the message suggests |
| `the judge refused the request (HTTP 400)` | The server may not accept a [fixed request setting](scoring.md#what-the-endpoint-must-accept) |
| The run stops with `run budget exhausted` | It reached a limit you set: [continue it](#limits-and-the-ledger) with a higher one |
| `internal error: ...` | Run the command again as `uv run duplexcua --debug ...` and [report it](../CONTRIBUTING.md#report-a-problem) |
