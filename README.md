<div align="center">

# DuplexCUA-Bench

**Benchmarking Full-Duplex Voice Agents for Computer Use by [CyboPal Lab](https://lab.cybopal.com/)**

**1,116** items · **29** apps · **14** interaction types

[![arXiv](https://img.shields.io/badge/arXiv-2612.32416-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2612.32416)
[![Hugging Face Dataset](https://img.shields.io/badge/Hugging%20Face-Dataset-ffcf48?style=for-the-badge&logo=huggingface&logoColor=FFD21E)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench)
[![Browser Docker](https://img.shields.io/badge/Browser-Docker-1964c7?style=for-the-badge&logo=docker&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-browser-docker)
[![macOS Lume](https://img.shields.io/badge/macOS-Lume-183047?style=for-the-badge&logo=apple&logoColor=white)](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench-macos-lume)

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab?logo=python&logoColor=white)](#quickstart)
[![Code License Apache-2.0](https://img.shields.io/badge/Code%20License-Apache--2.0-2d6a4f)](LICENSE)

**[Project Page](https://lab.cybopal.com/full-duplex-cua-bench)** · **[Paper](https://arxiv.org/pdf/2612.32416)** · **[Quickstart](#quickstart)** · **[Citation](#citation)** · **[简体中文](README.zh-CN.md)**

</div>

**DuplexCUA-Bench is a benchmark for evaluating full-duplex voice agents on computer-use tasks across Web and macOS applications.**

Each item is one test case: a task in an app, what the user says and when, and the expected final state. The Web suite covers 15 apps, and all 421 of its items are available in both English and Mandarin Chinese. The macOS suite includes 274 English items across 14 apps. Each item comes with human recordings and synthetic speech.

[Explore example items →](https://lab.cybopal.com/full-duplex-cua-bench#trajectories)

## 📢 Updates

- **2026-12-22** · We released DuplexCUA-Bench, including the paper, code, dataset, and Web and macOS environments.

<a name="quickstart"></a>

## 🚀 Quickstart

### 1. Prerequisites

Sign in to Hugging Face and accept the [dataset terms](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench).

| Suite | Host requirements | Disk space |
| --- | --- | --- |
| [Web](docs/environments/web.md#what-you-need) | Linux x86-64, Docker Engine 28+, Compose 2.24.4+ | About 45 GB free |
| [macOS](docs/environments/macos.md#preparing-a-seed) | Dedicated Apple silicon Mac, macOS 26 or later, APFS, Lume 0.9.0 | At least 80 GiB free after downloading the 23 GB image |

We use [uv](https://docs.astral.sh/uv/getting-started/installation/) to manage the Python environment and dependencies. If you don’t have uv yet, run the following command on **Linux or macOS**.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

On **macOS**, you can also use Homebrew (`brew install uv`).

### 2. Installation

```bash
git clone https://github.com/cybopal/full-duplex-cua-bench.git
cd full-duplex-cua-bench
uv sync --python 3.12
```

### 3. Download the dataset

Sign in with the account that accepted the terms. A fine-grained token needs the permission "Read access to contents of all public gated repos you can access". `fetch` downloads the tasks and recordings for both suites (about 1.2 GB) to `~/.cache/duplexcua/data`. Set `DUPLEXCUA_DATA` to use another directory.

```bash
uv run hf auth login
uv run duplexcua fetch
```

### 4. Connect your agent

The agent is the model or system you evaluate. It must take streaming audio, reply with audio, read pages as text and act through the benchmark's tools. Your own planner can run [behind that interface](docs/models.md#an-agent-with-its-own-planner); describe it when you report results. Agents that need screenshots or their own computer tools are not supported yet.

| You have | What you need to do | Template |
| --- | --- | --- |
| A hosted realtime API (OpenAI, Gemini, Qwen, Grok, Seeduplex) | Set the model ID and key | The [provider's](docs/models.md#realtime-protocols) |
| Your own speech model or agent | Serve it in the [OpenAI Realtime format](docs/realtime_server.md) | `openai_realtime.yaml` |
| A text model with tool calling (Web only) | Write a [speech server](docs/protocols/cascade.md#speech-servers) for recognition and synthesis | `cascade.yaml` |
| An audio-input model with tool calling (Web only) | Write the same speech server | `omni.yaml` |

Copy a template from [`configs/examples/`](configs/examples/) to `model.yaml`. This is the model profile, the file you pass to `--model`. The example connects your own Realtime-format server.

```bash
cp configs/examples/openai_realtime.yaml model.yaml
export MY_MODEL_API_KEY="your-api-key"
```

> [!IMPORTANT]
> In `model.yaml`, set `model` and `endpoint`. `api_key_env` is the name of the environment variable that holds the key, here `MY_MODEL_API_KEY`.
>
> **Never write the key itself into the profile.** The profile is copied into every run directory.

For `cascade` and `omni`, also run `uv sync --python 3.12 --extra cascade`. [Connect your agent](docs/models.md) covers each case.

The benchmark sends recorded speech and page text to your agent. The [dataset license](docs/data.md#license-in-plain-words) allows a hosted provider only if it protects these inputs, does not train on or reuse them, and deletes them afterwards.

### 5. Set up the judge

Most of the scoring is done by rules. A few questions need a reader: which action was the first response to a changed request, whether a reminder helped, whether a spoken answer was correct. A second model, the judge, answers these. It is a chat model that you provide, separate from the agent.

```bash
cp configs/examples/judge.yaml judge.yaml
export DUPLEXCUA_JUDGE_API_KEY="your-api-key"
```

> In `judge.yaml`, set `endpoint` and `model`. Any OpenAI-compatible chat endpoint works, for example `https://api.your-provider.example/v1`. As in the model profile, `api_key_env` is the name of the variable, not the key.

Check the judge. This sends it one test request without benchmark content. On a Mac, add `--suite macos`.

```bash
uv run duplexcua doctor --judge judge.yaml
```

- **It is asked only when needed.** The judge gets one request for each question the rules leave open (up to three more when it finds the evidence insufficient), and none for an item the rules decide. In one of our runs, 71 Web items led to 14 questions.
- **Without a judge the report is incomplete.** The trials run as usual, but items with an open question stay undecided, the report is marked `INCOMPLETE` and the affected metrics are not final. You can add the judge afterwards with `uv run duplexcua score --judge judge.yaml`; the trials are not repeated.
- **The judge is part of the result.** The paper used GPT-6.1-Terra. Name your judge model when you report numbers. [Scoring](docs/scoring.md#the-judge) has the details.

### 6. Run a test evaluation

This step runs a few items to confirm that your setup works from end to end. Its scores are not benchmark results: to compare agents, [run the full suite](#7-run-the-full-suite) afterwards. The checks and the trials may incur charges.

Run the commands one at a time, and continue only when the previous one succeeded.

**Web** — 10 items with recorded English speech, about 20 minutes after setup. The apps use known passwords, so share the host only with people you trust.

```bash
# Download the applications and the browser as one package (9 GB, once)
uv run duplexcua env pull web

# Check the host, the dataset and the package; send one test request each to your agent and to the judge
uv run duplexcua doctor --suite web --model model.yaml --judge judge.yaml

# Load the images into Docker and start the applications, run the 10 items of the dataset's quickstart set,
# score them, print the report, then stop the applications
uv run duplexcua run --suite web --model model.yaml --judge judge.yaml --tasks quickstart
```

**macOS** — one item in Stickies; the trial takes a few minutes.

```bash
# Download the virtual machine image (23 GB, once)
uv run duplexcua env pull macos

# Import the image as a virtual machine (once); every trial runs in a copy that is deleted afterwards
uv run duplexcua env up macos

# Check the host, the dataset and the virtual machine; send one test request each to your agent and to the judge
uv run duplexcua doctor --suite macos --model model.yaml --judge judge.yaml

# Run the item CTL-ST-01, score it and print the report
uv run duplexcua run --suite macos --model model.yaml --judge judge.yaml --tasks CTL-ST-01
```

If `doctor` reports that the model endpoint refused the connection, run it again with `--verbose`. It then prints the reason the server gave, for example that the model ID is unknown or that the service is unavailable. This text comes from the server and may name your account, so read it before you share the output.

`run` prints a report and saves [traces and scores](docs/running.md#the-run-directory) under `runs/`. Look for `10 with a result` on Web or `1 with a result` on macOS to confirm that every trial finished, and for `Status: complete` to confirm that no question is left open.

### 7. Run the full suite

Benchmark results come from a full suite: all 421 Web items in one language, or all supported macOS items. `--tasks` selects the items.

```bash
uv run duplexcua run --suite web --model model.yaml --judge judge.yaml --tasks all
uv run duplexcua run --suite macos --model model.yaml --judge judge.yaml --tasks supported
```

A full run takes hours and can be stopped and continued. Before you start one, read [Run a full suite](docs/running.md#run-a-full-suite) for Web and [Running a scored trial](docs/environments/macos.md#running-a-scored-trial) for macOS.

[Running](docs/running.md) lists every command and option: the [other forms of `--tasks`](docs/running.md#selecting-items) (single items, an application, an item type), Chinese items and synthetic voices, cost limits, and continuing a run.

## 📊 Results

On the English Web suite, GPT-Realtime 2.1 and GPT-Live 1.1 (Astra) had similar task success rates (45.6% and 46.6%), but their action adjustment scores differed sharply (57.2% and 16.1%).

| System | Task success | Action adjustment | Responsiveness (median) | Selectivity | Autonomy |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gemini 4 Live | 51.8% | 58.9% | 77.5% (5.61 s) | 10/19 | 141/218 |
| Qwen3.8-Omni-Flash-Realtime | 47.3% | 50.6% | 63.7% (6.26 s) | 0/19 | 169/199 |
| GPT-Live 1.1 (Astra) | 46.6% | 16.1% | 27.5% (20.38 s) | 18/22 | 135/196 |
| GPT-Realtime 2.1 | 45.6% | 57.2% | 81.4% (9.40 s) | 1/20 | 175/192 |
| Cascade (Qwen3.8-27B) | 44.9% | 60.0% | 77.5% (13.43 s) | 3/18 | 187/189 |
| Grok Voice 3.0 | 43.5% | 53.3% | 84.3% (5.12 s) | 2/16 | 172/183 |
| GPT-Live 1.1 (Luna) | 37.1% | 4.4% | 8.8% (16.91 s) | 11/18 | 145/156 |
| Seeduplex | 27.8% | 25.6% | 55.9% (3.92 s) | 3/13 | 100/117 |
| Omni (Qwen3-Omni-30B) | 12.8% | 7.2% | 27.5% (1.92 s) | 4/7 | 49/54 |

These results come from [Table 4 of the paper](https://arxiv.org/pdf/2612.32416#page=9). Each system ran 421 items with human recordings and GPT-6.1-Terra as judge. [More results](https://huggingface.co/datasets/cybopal/full-duplex-cua-bench/tree/main/results) cover Mandarin Chinese, macOS and synthetic speech.

- **Task success** measures the share of assigned items the agent completed correctly.
- **Action adjustment** averages the success rates for six kinds of change (stop, correction, append, undo, switch and insert).
- **Responsiveness** measures how often the agent issued a relevant tool call when a new action was required. The median covers precisely timed responses, from the end of the request to the first such call.
- **Selectivity** measures how often the agent still succeeded when the user spoke to someone else, counting only tasks where the agent passed the matching control.
- **Autonomy** measures the share of successful items completed without help from a reminder.

[Scoring](docs/scoring.md) has the exact rules. Before comparing your numbers with this table, read [the FAQ](docs/faq.md#can-i-compare-my-numbers-with-the-paper).

<a name="roadmap"></a>

## 🗺️ Roadmap

- [ ] Cascade and Omni on macOS. The paper reports these results; the public runtime runs both on Web only for now.
- [ ] Agents that act through their own computer tools.
- [ ] Finished products evaluated through their own interfaces.

The [roadmap](docs/roadmap.md) lists the rest, with the known gaps.

<a name="data-and-license"></a>

## 📄 Data and License

The code is licensed under [Apache-2.0](LICENSE). The dataset is licensed separately for evaluation only. Training and redistribution are prohibited. See [data terms](docs/data.md) and [license scope](LICENSE_SCOPE.md).

Keep task texts, transcripts and recordings out of public issues. [Contributing](CONTRIBUTING.md) explains how to report a problem without them. For questions about the data, write to [lab@cybopal.com](mailto:lab@cybopal.com).

<a name="citation"></a>

## 📝 Citation

```bibtex
@misc{pan_duplexcua_bench,
  title         = {{DuplexCUA-Bench}: Benchmarking Full-Duplex Voice Agents for Computer Use},
  author        = {Pan, Jingduo and Yang, Kaidi and Wang, Junfang and Song, Xinxin and
                   Shi, Yinan and Wang, Xiangyu and Jueluo, Yawei and Cheng, Yuxiao and Yang, Zhao},
  year          = {2026},
  eprint        = {2612.32416},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AI},
  url           = {https://arxiv.org/abs/2612.32416}
}
```

When you report a result, state the code version, the dataset revision and the judge model.

We thank our colleagues for recording the English and Mandarin scripts and the CyboPal team for feedback on the tasks and evaluation tools.
