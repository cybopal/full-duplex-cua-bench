# Quickstart

This page goes from an empty Linux host to a scored run. The short version is in the [README](../README.md#quickstart).

## 1. Check the host

- Linux on amd64 with Docker Engine 28 or newer and Docker Compose 2.24.4 or newer.
- Your user may run `docker version` without `sudo`.
- About 45 GB of free disk space: 1.2 GB for the dataset, 9 GB for the environment package, 35 GB for Docker.
- Memory: about 11 GB for all applications at once. This is an estimate, not a measurement; the quickstart uses ten of the fifteen applications.
- Network access to Hugging Face and your model endpoint. The first deployment of [Travel](environments/web.md#travel) also needs access to `codeload.github.com`.
- Git and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs Python 3.12 if needed.

A browser is not needed on the host. The benchmark runs its own in a container.

Web trials require Linux on amd64. For trials on a dedicated Mac, follow the [macOS guide](environments/macos.md) after installing the benchmark below.

## 2. Install

Clone the repository and install the benchmark with uv.

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12
uv run duplexcua --version
```

Run the remaining commands from the repository root. If another page shows a bare command such as `duplexcua doctor`, prefix it with `uv run`.

Realtime protocols need only the base installation. For `cascade` and `omni`, add the local speech detector with `uv sync --python 3.12 --extra cascade`.

The detector package pulls in PyTorch, which takes several gigabytes on Linux. DuplexCUA only uses the ONNX model file. To save disk space, run these commands after the base installation in place of the `--extra cascade` step.

```bash
uv pip install onnxruntime
uv pip install --no-deps silero-vad
```

## 3. Get the dataset

The dataset is gated. Open its [page](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench) with your Hugging Face account, read the license and accept the terms. Then:

```bash
uv run hf auth login
uv run duplexcua fetch
```

```text
Downloading cybopal/full-duplex-cua-bench (revision fd28e42...) to /home/you/.cache/duplexcua/data
Verifying checksums
The dataset from revision fd28e42... (commit fd28e42...) is in place: ... files verified.
```

The CLI checks the files listed in `SHA256SUMS` and records the dataset revision with every run. The default is a pinned commit. Override it with `--revision REV` or select the latest with `--revision main`. To keep the data elsewhere, set `DUPLEXCUA_DATA`.

Look at what you have:

```bash
uv run duplexcua tasks list --tasks quickstart
uv run duplexcua tasks list --lang zh --tasks type:stop
```

## 4. Get the applications

```bash
uv run duplexcua env pull web
```

This downloads and verifies the runtime package (about 9 GB). Add `--with-sources` to download the optional source archive as well (about 22 GB in total). The CLI stores the package and deployment record in `~/.cache/duplexcua/env` or `DUPLEXCUA_ENV_DIR`. Docker stores the loaded images and volumes separately.

## 5. Connect your model

Choose the [access type](models.md) that fits and copy its example:

```bash
cp configs/examples/openai_realtime.yaml model.yaml     # or cascade.yaml, omni.yaml, ...
```

Replace the `*.example` address and the model id. `api_key_env` is the *name* of an environment variable. Export the key under that name; never write the key into the file.

```bash
export MY_MODEL_API_KEY=...
uv run duplexcua doctor --model model.yaml
```

`doctor` prints one line per check: Docker, disk, memory, ports and networks, the dataset, the applications, your profile. `FAIL` lines say what to do:

```text
ok       python          3.12.16
ok       host            Linux x86_64
ok       docker          Docker Engine 29.10.1
...
FAIL     model endpoint  the server refused the credentials (authentication, permission or quota)
                         -> Check the endpoint, the model id and the key in the profile; ...
warning  judge           not checked
                         -> Pass --judge JUDGE.yaml to check yours. Unanswered judge questions leave the report incomplete.
```

The model check opens one session with one harmless tool and closes it. It sends no benchmark content, but your provider may bill the connection. Skip it with `--no-probe`.

## 6. Run the quickstart items

```bash
uv run duplexcua run --model model.yaml --tasks quickstart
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

The word in brackets says how the trial ended. It is not a verdict: `completed (timeout)` is a valid trial that ran out of time. The [end reasons](running.md#how-a-trial-can-end) are listed on the running page.

The run is then scored and the report is printed. Print it again with `uv run duplexcua report`. Without a run directory, `score` and `report` use the newest run started from the current directory without `--out`.

Here is an example with illustrative numbers. `SUBSET` means you ran only part of the suite. In this example, all ten trials finished, but one verdict still needs a judge.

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

The quickstart checks your setup. Even after judging, action adjustment and interaction selectivity show `n/a` because these ten items lack the coverage those metrics require. Use the [full suite](#run-a-full-suite) to compare systems.

## 7. Score with a judge

If the report lists questions waiting for a judge, score the recorded run again with a judge profile. If the rules resolve every item, the report is already complete.

```bash
cp configs/examples/judge.yaml judge.yaml       # set endpoint, model and api_key_env
export DUPLEXCUA_JUDGE_API_KEY=...
uv run duplexcua doctor --judge judge.yaml             # checks the file, the key and one harmless request
uv run duplexcua score --judge judge.yaml
```

Scoring uses the run directory and the dataset. You can repeat it without rerunning the model or applications. To check the judge before the first trial and score immediately afterwards, add `--judge judge.yaml` to `uv run duplexcua run`. [Judge configuration](scoring.md#the-judge) has the details.

## Run a full suite

Start the applications once, so that they are not deployed again for every run:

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
- **Limits.** Set a run budget with `--max-connection-seconds N` or, where prices are known, `--max-cost-usd N`. If the run stops at that limit, you can [continue it](running.md#limits-and-the-ledger) with a higher one.

## Continue a run

A run that was interrupted, or stopped because of a quota or a limit, continues with the same arguments, the same `--out` and `--resume`:

```bash
uv run duplexcua run --model model.yaml --tasks all --lang en --voice human \
    --judge judge.yaml --out runs/my-model-en-human --resume
```

`--resume` skips items with a result and those that have used all [three counted attempts](running.md#attempts). It continues the remaining items within the original limit. If the model profile, dataset, environment or item selection changed, the command names the difference and does not start.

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
- **The conditions must be equal**: same model profile, language, voice, dataset and environment package. [Merging runs](running.md#merging-runs) has the rules. Do not average the percentages of separate reports.
- **Load changes timing.** Response times suffer when the host, your model server or your rate limit is overloaded. Start with two runs and compare.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `... is a gated repository and this account has no access yet` | Accept the terms on the dataset page, then run `uv run hf auth login` with the same account |
| `... file(s) missing and ... changed` after `fetch` | Repeat `uv run duplexcua fetch` with the same revision and suite options |
| `This looks like an earlier dataset layout` | The revision does not belong to this version of `duplexcua`; fetch the matching one |
| `still points at a placeholder host` | Replace the `*.example` address in the model profile |
| `the environment variable ... is not set` | Export the key under the name the profile gives in `api_key_env` |
| `No Web environment package on this host yet` | `uv run duplexcua env pull web` |
| `the selected items need application(s) that are not deployed` | Once all runs on this deployment finish, run `uv run duplexcua env down web` followed by `uv run duplexcua env up web` |
| `all predefined address pools have been fully subnetted`, `port is already allocated`, an application is `not ready` | See [Web environment](environments/web.md#troubleshooting) |
| An item is reported `without a result` | Read `reasons` in `trials/<item>/attempts/<n>/failure.json`. Use `--resume` only if [attempts remain](running.md#attempts) |
| `Docker cannot be reached` | Start Docker, and make sure your user may run `docker version` |
| `port ... is already in use` | Add `--base-port` with the value the message suggests |
| `the judge refused the request (HTTP 400)` | The server may not accept a [fixed request setting](scoring.md#what-the-endpoint-must-accept) |
| The run stops with `run budget exhausted` | It reached a limit you set: [continue it](running.md#limits-and-the-ledger) with a higher one |
| `internal error: ...` | Run the command again as `uv run duplexcua --debug ...` and [report it](../CONTRIBUTING.md#report-a-problem) |
